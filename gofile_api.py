"""
Gofile API Client
A Python client for interacting with the Gofile API.
Supports file uploads, folder management, content operations, and more.
"""

import hashlib
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Union

import requests
from requests_toolbelt import MultipartEncoder

from upload_common import (
    BACKOFF_BASE_SECONDS,
    UPLOAD_RETRY_DELAY,
    ProgressCallback,
    ProgressTrackingFile,
)


class GofileAPIError(Exception):
    """Base exception for Gofile API errors."""


class GofileHTTPError(GofileAPIError):
    """Exception for HTTP-level errors (network, timeout, etc)."""


class GofileResponseError(GofileAPIError):
    """Exception for API response errors (invalid status, etc)."""


class RateLimitException(GofileAPIError):
    """Exception raised when API rate limit is exceeded."""


class _UploadCutOff(Exception):
    """An upload connection dropped before the whole file was sent."""

    def __init__(self, error: Exception):
        super().__init__(str(error))
        self.error = error


class GofileAPI:
    """Client for interacting with the Gofile API."""

    # Base URLs
    BASE_API_URL = "https://api.gofile.io"
    BASE_UPLOAD_URL = "https://upload.gofile.io"

    # Regional upload endpoints
    UPLOAD_REGIONS = {
        'auto': 'https://upload.gofile.io',
        'eu-par': 'https://upload-eu-par.gofile.io',
        'na-phx': 'https://upload-na-phx.gofile.io',
        'na-nyc': 'https://upload-na-nyc.gofile.io',
        'ap-sgp': 'https://upload-ap-sgp.gofile.io',
        'ap-hkg': 'https://upload-ap-hkg.gofile.io',
        'ap-tyo': 'https://upload-ap-tyo.gofile.io',
        'ap-syd': 'https://upload-ap-syd.gofile.io',
        'sa-sao': 'https://upload-sa-sao.gofile.io',
    }

    # Tried in order when an upload is cut off mid-send. On 2026-12-05
    # upload.gofile.io round-robined between the na-nyc server and
    # 23.237.53.186, which belongs to no published region and aborted every
    # upload ~30s in. A retry must reach a different server, so the regional
    # hostnames are used: na-nyc (nearest, without the bad server) first.
    UPLOAD_FALLBACK_REGIONS = ('na-nyc', 'na-phx', 'eu-par')

    def __init__(self, api_token: Optional[str] = None, timeout: int = 30,
                 upload_stall_timeout: int = 120,
                 on_rate_limit: Optional[Callable[[int, int, int], None]] = None,
                 on_upload_retry: Optional[Callable[[str], None]] = None):
        """
        Initialize the Gofile API client.

        Args:
            api_token: Your Gofile API token (optional for guest uploads)
            timeout: Request timeout in seconds for non-upload requests (default: 30)
            upload_stall_timeout: Seconds of no upload progress before timing out (default: 120)
            on_rate_limit: Called as (wait_seconds, retry_number, max_retries)
                before each backoff wait. Without it the notice is printed,
                which a windowed build (no console) silently discards.
            on_upload_retry: Called with a message when an upload that was
                cut off is retried on another server.
        """
        self.api_token = api_token
        self.timeout = timeout
        self.upload_stall_timeout = upload_stall_timeout
        self.on_rate_limit = on_rate_limit
        self.on_upload_retry = on_upload_retry
        self.session = requests.Session()
        if api_token:
            self.session.headers.update({
                'Authorization': f'Bearer {api_token}'
            })

    def _handle_response(self, response: requests.Response) -> Dict[str, Any]:
        """
        Handle API response and extract data.

        Rate limits are signalled by raising RateLimitException; backoff is
        owned by _make_request_with_retry, which is the only layer that can
        actually reissue the request.
        """
        try:
            response.raise_for_status()
            data = response.json()
            if data.get('status') == 'ok':
                return data.get('data', {})

            raise GofileResponseError(f"API Error: {data}")
        except requests.exceptions.HTTPError as e:
            if response.status_code == 429:
                raise RateLimitException(f"Rate limit exceeded: {e}") from e
            raise GofileHTTPError(f"HTTP Error: {e}") from e
        except GofileAPIError:
            raise
        except Exception as e:
            raise GofileAPIError(f"Error: {e}") from e


    def _execute_request(self, method: str, url: str, **kwargs):
        """Execute HTTP request based on method type."""
        if method == 'get':
            return self.session.get(url, timeout=self.timeout, **kwargs)
        if method == 'post':
            return self.session.post(url, timeout=self.timeout, **kwargs)
        if method == 'put':
            return self.session.put(url, timeout=self.timeout, **kwargs)
        if method == 'delete':
            return self.session.delete(url, timeout=self.timeout, **kwargs)

        raise ValueError(f"Unsupported HTTP method: {method}")

    def _handle_rate_limit(self, attempt: int, max_retries: int):
        """Handle rate limit with exponential backoff.

        Uses exponential backoff (2^attempt * base) to avoid overwhelming the API
        while giving progressively longer recovery time as failures increase.
        This is the standard approach for handling rate limits in distributed systems.
        """
        if attempt < max_retries:
            wait_time = (2 ** attempt) * BACKOFF_BASE_SECONDS
            if self.on_rate_limit:
                self.on_rate_limit(wait_time, attempt + 1, max_retries)
            else:
                print(f"⚠ Rate limit (429) - Waiting {wait_time}s before retry {attempt + 1}/{max_retries}...")
            time.sleep(wait_time)
            return True

        raise RateLimitException(f"Rate limit exceeded after {max_retries} retries. Please wait a few minutes.")

    def _make_request_with_retry(self, method: str, url: str, max_retries: int = 3, **kwargs):
        """
        Make an API request, retrying on rate limits and transient failures.

        Every api.gofile.io call goes through here. Gofile enforces
        undisclosed per-endpoint limits and bans IPs that keep hitting them,
        so a 429 must always be followed by a pause, never an immediate
        repeat or a silent failure.

        Args:
            method: HTTP method ('get', 'post', 'put', 'delete')
            url: Request URL
            max_retries: Maximum number of retries
            **kwargs: Additional arguments to pass to requests

        Returns:
            Response data
        """
        # A 429 means the server did not act on the request, so any method
        # may be reissued after one. A dropped connection or timeout gives
        # no such guarantee: POST (createFolder, copy, ...) may already have
        # run, and repeating it would create a second folder or copy.
        retry_network_errors = method != 'post'

        for attempt in range(max_retries + 1):
            try:
                response = self._execute_request(method, url, **kwargs)

                if response.status_code == 429:
                    self._handle_rate_limit(attempt, max_retries)
                    continue

                return self._handle_response(response)

            except (requests.exceptions.ConnectionError,
                    requests.exceptions.Timeout) as e:
                # Only transient network faults are worth reissuing; an auth
                # failure or a malformed request will fail identically.
                if not retry_network_errors:
                    raise GofileHTTPError(f"Request failed: {e}") from e
                if attempt == max_retries:
                    raise GofileHTTPError(
                        f"Request failed after {max_retries} retries: {e}"
                    ) from e
                time.sleep((2 ** attempt) * BACKOFF_BASE_SECONDS)

        raise RateLimitException("Max retries exceeded")

    # ===== UPLOAD OPERATIONS =====

    def upload_file(self,
                    file_path: str,
                    folder_id: Optional[str] = None,
                    region: str = 'auto',
                    progress_callback: Optional[ProgressCallback] = None) -> Dict[str, Any]:
        """
        Upload a file to Gofile.

        Args:
            file_path: Path to the file to upload
            folder_id: Destination folder ID (optional, creates new folder if not provided)
            region: Upload region ('auto', 'eu-par', 'na-phx', 'ap-sgp', 'ap-hkg', 'ap-tyo', 'sa-sao')
            progress_callback: Called with (bytes_sent, total_size) as the
                upload proceeds (optional)

        Returns:
            Dictionary containing upload response with file information
        """
        file_path_obj = Path(file_path)
        if not file_path_obj.exists():
            raise FileNotFoundError(f"File not found: {file_path}")
        if not file_path_obj.is_file():
            raise ValueError(f"Path is not a file: {file_path}")

        regions = [region] + [r for r in self.UPLOAD_FALLBACK_REGIONS
                              if r != region]
        for attempt, attempt_region in enumerate(regions):
            try:
                return self._upload_once(file_path_obj, folder_id,
                                         attempt_region, progress_callback)
            except _UploadCutOff as cut:
                # Only a send cut off before the whole file went out is
                # retried: the server cannot have stored an incomplete body,
                # so the retry cannot leave a duplicate behind.
                if attempt == len(regions) - 1:
                    raise cut.error
                message = (f"Upload cut off by the {attempt_region} server "
                           f"({cut.error}) - retrying on "
                           f"{regions[attempt + 1]}")
                if self.on_upload_retry:
                    self.on_upload_retry(message)
                else:
                    print(f"⚠ {message}")
                time.sleep(UPLOAD_RETRY_DELAY)

        raise AssertionError("unreachable")

    def _upload_once(self, file_path_obj: Path, folder_id: Optional[str],
                     region: str,
                     progress_callback: Optional[ProgressCallback]
                     ) -> Dict[str, Any]:
        """
        Send one upload attempt to the given region's server.

        Raises _UploadCutOff if the connection drops before the whole file
        was read into the request; any other failure propagates as is.
        """
        upload_url = self.UPLOAD_REGIONS.get(region, self.BASE_UPLOAD_URL)
        url = f"{upload_url}/uploadfile"
        total_size = file_path_obj.stat().st_size

        with open(file_path_obj, 'rb') as f:
            tracked = ProgressTrackingFile(
                f, self.upload_stall_timeout, progress_callback, total_size
            )

            # MultipartEncoder streams the body in chunks. Passing the file via
            # requests' files= would buffer the whole multipart body in memory
            # and read the file in a single call, leaving no progress steps.
            fields = {'file': (file_path_obj.name, tracked,
                               'application/octet-stream')}
            if folder_id:
                fields['folderId'] = folder_id
            encoder = MultipartEncoder(fields=fields)

            # timeout must stay None: urllib3 keeps the connect timeout on the
            # socket for the entire body send (the read timeout only applies
            # once the body is out), and any numeric timeout puts the socket
            # in per-send polling mode -- which throttled large uploads to a
            # fraction of line speed and aborted busy sends mid-upload.
            # ProgressTrackingFile's stall check is the guard against a dead
            # upload.
            try:
                response = self.session.post(
                    url, data=encoder,
                    headers={'Content-Type': encoder.content_type},
                    timeout=None
                )
            except requests.exceptions.ConnectionError as e:
                if tracked.bytes_read < total_size:
                    raise _UploadCutOff(e) from e
                raise
            return self._handle_response(response)

    # ===== FOLDER OPERATIONS =====

    def create_folder(self,
                      parent_folder_id: str,
                      folder_name: Optional[str] = None,
                      public: Optional[bool] = None) -> Dict[str, Any]:
        """
        Create a new folder.

        Args:
            parent_folder_id: ID of the parent folder
            folder_name: Name for the new folder (optional, auto-generated if not provided)
            public: Shareable by link. Omit to inherit the parent's setting.

        Returns:
            Dictionary containing the new folder information
        """
        url = f"{self.BASE_API_URL}/contents/createFolder"

        payload = {'parentFolderId': parent_folder_id}
        if folder_name:
            payload['folderName'] = folder_name
        if public is not None:
            payload['public'] = public

        return self._make_request_with_retry('post', url, json=payload)

    def get_content(self,
                    content_id: str,
                    password: Optional[str] = None,
                    is_hashed: bool = False,
                    page: Optional[int] = None,
                    page_size: Optional[int] = None,
                    sort_field: Optional[str] = None,
                    sort_direction: Optional[int] = None,
                    content_filter: Optional[str] = None,
                    max_depth: Optional[int] = None) -> Dict[str, Any]:
        """
        Get detailed information about a folder and its contents.

        Accepts a content UUID or a share code (8-character on new content,
        6-character legacy). Premium-only for API access to listings.

        Args:
            content_id: UUID or share code of the folder (or file)
            password: Password for protected content (optional)
            is_hashed: Set True when password is already a SHA-256 hex digest.
                Defaults to False, so a plain password is hashed here.
            page: Page number, starting at 1 (optional)
            page_size: Items per page (optional)
            sort_field: 'createTime' (default), 'name', 'size', 'downloads'
                or 'mimetype' (optional)
            sort_direction: 1 ascending, -1 descending (optional)
            content_filter: Case-insensitive substring filter on child names
                and tags (optional)
            max_depth: Nested children depth, 1-16 (optional)

        Returns:
            Dictionary containing folder details and contents
        """
        params = {}
        if password:
            # The API expects a SHA-256 hex digest. Whether the caller already
            # hashed it must be stated, not guessed: a 64-character plaintext
            # password would otherwise be sent unhashed.
            if not is_hashed:
                password = hashlib.sha256(password.encode()).hexdigest()
            params['password'] = password
        if page_size is not None:
            params['pageSize'] = page_size
        if sort_field is not None:
            params['sortField'] = sort_field
        if sort_direction is not None:
            params['sortDirection'] = sort_direction
        if content_filter is not None:
            params['contentFilter'] = content_filter
        if max_depth is not None:
            params['maxdepth'] = max_depth
        if page is not None:
            params['page'] = page

        url = f"{self.BASE_API_URL}/contents/{content_id}"
        return self._make_request_with_retry('get', url, params=params)

    # ===== CONTENT OPERATIONS =====

    def update_content(self,
                       content_id: str,
                       attribute: str,
                       attribute_value: Union[str, bool, int]) -> Dict[str, Any]:
        """
        Update a specific attribute of a file or folder.

        Args:
            content_id: Content UUID (share codes are not accepted by mutations)
            attribute: Attribute to modify ('name', 'description', 'tags',
                'public', 'expiry', 'password', 'modTime')
            attribute_value: New value for the attribute. For removable
                attributes (description, tags, password, expiry) an empty
                value deletes them.

        Returns:
            Dictionary containing update confirmation
        """
        url = f"{self.BASE_API_URL}/contents/{content_id}/update"

        # Convert boolean to string if needed
        if isinstance(attribute_value, bool):
            attribute_value = str(attribute_value).lower()

        payload = {
            'attribute': attribute,
            'attributeValue': attribute_value
        }

        return self._make_request_with_retry('put', url, json=payload)

    def delete_content(self, content_ids: Union[str, List[str]]) -> Dict[str, Any]:
        """
        Delete files and/or folders permanently.

        Args:
            content_ids: Single content ID or list of content IDs to delete

        Returns:
            Dictionary containing deletion confirmation
        """
        url = f"{self.BASE_API_URL}/contents"

        if isinstance(content_ids, list):
            content_ids = ','.join(content_ids)

        payload = {'contentsId': content_ids}

        return self._make_request_with_retry('delete', url, json=payload)

    def search_content(self,
                       folder_id: str,
                       search_string: str,
                       password: Optional[str] = None,
                       is_hashed: bool = False,
                       create_time_from: Optional[int] = None,
                       create_time_to: Optional[int] = None) -> Dict[str, Any]:
        """
        Search for files and folders within a specific folder, recursively.

        Args:
            folder_id: UUID or share code of the folder to search within
            search_string: Search string to match against names or tags
                (case-insensitive substring)
            password: Folder password, when protected (optional)
            is_hashed: Set True when password is already a SHA-256 hex digest
            create_time_from: Only content created at or after this Unix
                timestamp (optional)
            create_time_to: Only content created at or before this Unix
                timestamp (optional)

        Returns:
            Dictionary containing search results, keyed by content UUID
        """
        url = f"{self.BASE_API_URL}/contents/search"

        params = {
            'contentId': folder_id,
            'searchedString': search_string
        }
        if password:
            if not is_hashed:
                password = hashlib.sha256(password.encode()).hexdigest()
            params['password'] = password
        if create_time_from is not None:
            params['createTimeFrom'] = create_time_from
        if create_time_to is not None:
            params['createTimeTo'] = create_time_to

        return self._make_request_with_retry('get', url, params=params)

    def copy_content(self,
                     content_ids: Union[str, List[str]],
                     destination_folder_id: str,
                     password: Optional[str] = None,
                     is_hashed: bool = False) -> Dict[str, Any]:
        """
        Copy files and/or folders to a destination folder.

        Args:
            content_ids: Single content ID or list of content IDs to copy
            destination_folder_id: ID of the destination folder
            password: Password of the source content, when protected (optional)
            is_hashed: Set True when password is already a SHA-256 hex digest

        Returns:
            Dictionary containing copy confirmation
        """
        url = f"{self.BASE_API_URL}/contents/copy"

        if isinstance(content_ids, list):
            content_ids = ','.join(content_ids)

        payload = {
            'contentsId': content_ids,
            'folderId': destination_folder_id
        }
        if password:
            if not is_hashed:
                password = hashlib.sha256(password.encode()).hexdigest()
            payload['password'] = password

        return self._make_request_with_retry('post', url, json=payload)

    def move_content(self,
                     content_ids: Union[str, List[str]],
                     destination_folder_id: str) -> Dict[str, Any]:
        """
        Move files and/or folders to a destination folder.

        Args:
            content_ids: Single content ID or list of content IDs to move
            destination_folder_id: ID of the destination folder

        Returns:
            Dictionary containing move confirmation
        """
        url = f"{self.BASE_API_URL}/contents/move"

        if isinstance(content_ids, list):
            content_ids = ','.join(content_ids)

        payload = {
            'contentsId': content_ids,
            'folderId': destination_folder_id
        }

        return self._make_request_with_retry('put', url, json=payload)

    def import_content(self,
                       content_ids: Union[str, List[str]],
                       password: Optional[str] = None,
                       is_hashed: bool = False) -> Dict[str, Any]:
        """
        Import shared content into your account's root folder.

        Args:
            content_ids: Single content ID or list of content IDs to import
            password: Password of the source content, when protected (optional)
            is_hashed: Set True when password is already a SHA-256 hex digest

        Returns:
            Dictionary containing per-content import results
        """
        url = f"{self.BASE_API_URL}/contents/import"

        if isinstance(content_ids, list):
            content_ids = ','.join(content_ids)

        payload = {'contentsId': content_ids}
        if password:
            if not is_hashed:
                password = hashlib.sha256(password.encode()).hexdigest()
            payload['password'] = password

        return self._make_request_with_retry('post', url, json=payload)

    # ===== DIRECT LINK OPERATIONS =====

    # Sentinel the API uses for "this direct link never expires".
    DIRECT_LINK_NEVER_EXPIRES = 4102444800

    def create_direct_link(self,
                          content_id: str,
                          expire_time: Optional[int] = None,
                          source_ips_allowed: Optional[List[str]] = None,
                          domains_allowed: Optional[List[str]] = None,
                          domains_blocked: Optional[List[str]] = None,
                          auth: Optional[List[str]] = None) -> Dict[str, Any]:
        """
        Create a direct access link to content.

        A content can carry up to 100 direct links, each with its own
        restrictions. Premium feature.

        Args:
            content_id: ID of the content
            expire_time: Unix timestamp for link expiration (optional)
            source_ips_allowed: List of allowed IP addresses (optional)
            domains_allowed: List of allowed referring domains (optional)
            domains_blocked: List of blocked referring domains (optional)
            auth: List of username:password combinations (optional)

        Returns:
            Dictionary containing direct link information
        """
        url = f"{self.BASE_API_URL}/contents/{content_id}/directlinks"

        payload = {}
        if expire_time is not None:
            payload['expireTime'] = expire_time
        if source_ips_allowed is not None:
            payload['sourceIpsAllowed'] = source_ips_allowed
        if domains_allowed is not None:
            payload['domainsAllowed'] = domains_allowed
        if domains_blocked is not None:
            payload['domainsBlocked'] = domains_blocked
        if auth is not None:
            payload['auth'] = auth

        return self._make_request_with_retry('post', url, json=payload)

    def update_direct_link(self,
                          content_id: str,
                          direct_link_id: str,
                          expire_time: Optional[int] = None,
                          source_ips_allowed: Optional[List[str]] = None,
                          domains_allowed: Optional[List[str]] = None,
                          domains_blocked: Optional[List[str]] = None,
                          auth: Optional[List[str]] = None) -> Dict[str, Any]:
        """
        Update an existing direct link configuration.

        PATCH semantics: a field left as None keeps its current value on the
        link. To REMOVE a restriction, pass an empty list ([]) — or
        DIRECT_LINK_NEVER_EXPIRES for expire_time.

        Args:
            content_id: ID of the content
            direct_link_id: ID of the direct link to update
            expire_time: New Unix timestamp for expiration; pass
                DIRECT_LINK_NEVER_EXPIRES (4102444800) for "never" (optional)
            source_ips_allowed: Replacement IP allowlist; [] clears it (optional)
            domains_allowed: Replacement allowed-domains list; [] clears it (optional)
            domains_blocked: Replacement blocked-domains list; [] clears it (optional)
            auth: Replacement username:password pairs; [] clears them (optional)

        Returns:
            Dictionary containing update confirmation
        """
        url = f"{self.BASE_API_URL}/contents/{content_id}/directlinks/{direct_link_id}"

        # 'is not None' everywhere: an empty list is a meaningful value here
        # (it clears the restriction) and must reach the API, not be dropped.
        payload = {}
        if expire_time is not None:
            payload['expireTime'] = expire_time
        if source_ips_allowed is not None:
            payload['sourceIpsAllowed'] = source_ips_allowed
        if domains_allowed is not None:
            payload['domainsAllowed'] = domains_allowed
        if domains_blocked is not None:
            payload['domainsBlocked'] = domains_blocked
        if auth is not None:
            payload['auth'] = auth

        return self._make_request_with_retry('put', url, json=payload)

    def delete_direct_link(self,
                          content_id: str,
                          direct_link_id: str) -> Dict[str, Any]:
        """
        Delete a direct link.

        Args:
            content_id: ID of the content
            direct_link_id: ID of the direct link to delete

        Returns:
            Dictionary containing deletion confirmation
        """
        url = f"{self.BASE_API_URL}/contents/{content_id}/directlinks/{direct_link_id}"

        return self._make_request_with_retry('delete', url)

    # ===== ACCOUNT OPERATIONS =====

    def create_account(self, email: Optional[str] = None) -> Dict[str, Any]:
        """
        Create an account — no token needed, this is the entry point.

        With no email a guest account is created and its token returned
        immediately in the response. With an email, a standard account is
        created and a sign-in link (carrying the token) is emailed instead.

        Args:
            email: Email address for a standard, recoverable account.
                Omit for an anonymous guest account.

        Returns:
            Dictionary containing account info (id, rootFolder, tier, and —
            for guest accounts — the token)
        """
        url = f"{self.BASE_API_URL}/accounts"

        payload = {}
        if email:
            payload['email'] = email

        # Deliberately bypass the session: this call must NOT send any stored
        # Authorization header, since it creates a fresh account.
        response = requests.post(url, json=payload, timeout=self.timeout)
        return self._handle_response(response)

    def get_account_id(self) -> Dict[str, Any]:
        """
        Get the account ID associated with the API token.

        Returns:
            Dictionary containing account ID
        """
        url = f"{self.BASE_API_URL}/accounts/getid"

        return self._make_request_with_retry('get', url)

    def get_account_details(self, account_id: str) -> Dict[str, Any]:
        """
        Get detailed information about an account.

        Args:
            account_id: The account ID

        Returns:
            Dictionary containing account details
        """
        url = f"{self.BASE_API_URL}/accounts/{account_id}"

        return self._make_request_with_retry('get', url)

    def reset_token(self, account_id: str) -> Dict[str, Any]:
        """
        Reset the API token (new token will be sent to email).

        The old token stops working immediately. Never reset a GUEST
        account's token: its synthetic address reaches no inbox, so the new
        token is lost and the account becomes unrecoverable.

        Args:
            account_id: The account ID

        Returns:
            Dictionary containing reset confirmation
        """
        url = f"{self.BASE_API_URL}/accounts/{account_id}/resettoken"

        return self._make_request_with_retry('post', url)


# ===== UTILITY FUNCTIONS =====

def hash_password(password: str) -> str:
    """
    Hash a password using SHA-256.

    Args:
        password: Plain text password

    Returns:
        SHA-256 hash of the password
    """
    return hashlib.sha256(password.encode()).hexdigest()


if __name__ == "__main__":
    # Example usage
    print("Gofile API Client")
    print("-" * 50)

    # Example 1: Guest upload (no token required)
    print("\nExample 1: Guest Upload")
    print("api = GofileAPI()")
    print("result = api.upload_file('myfile.txt')")

    # Example 2: Upload with token to specific folder
    print("\nExample 2: Authenticated Upload")
    print("api = GofileAPI(api_token='YOUR_TOKEN')")
    print("result = api.upload_file('myfile.txt', folder_id='abc123')")

    # Example 3: Create folder and manage content
    print("\nExample 3: Folder Management")
    print("folder = api.create_folder('parent_folder_id', 'My New Folder')")
    print("content = api.get_content('folder_id')")

    # Example 4: Update content settings
    print("\nExample 4: Update Content")
    print("api.update_content('content_id', 'public', True)")
    print("api.update_content('content_id', 'name', 'New Name')")

    print("\n" + "-" * 50)
    print("For full documentation, see API Documentation.md")
