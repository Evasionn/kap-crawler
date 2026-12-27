"""KAP Crawler - Simple and efficient announcement scraper."""

import logging
import re
import time
from typing import Dict, List, Optional
from urllib.parse import urljoin
from datetime import datetime, timedelta

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

# KAP returns at most this many rows per query, without any pagination token.
MAX_RESULTS_PER_QUERY = 2000
# Longest date range sent in a single query.
MAX_WINDOW_DAYS = 30


class KapApiError(Exception):
    """KAP could not be reached or answered with something unusable."""


def _split_codes(value) -> List[str]:
    """Normalise a KAP code field (None, "AAA, BBB" or a list) to a list of codes."""
    if not value:
        return []
    parts = value if isinstance(value, list) else [value]
    codes = []
    for part in parts:
        for code in re.split(r"[,;\s]+", str(part)):
            code = code.strip("[]'\"")
            if code and code not in codes:
                codes.append(code)
    return codes


class Crawler:
    """Simple KAP announcement crawler.
    
    Fetches announcements from KAP API for both companies and funds.
    """
    
    root_url = "https://www.kap.org.tr"
    
    def __init__(self, request_delay: float = 1.0, timeout: int = 30):
        """Initialize crawler.
        
        Args:
            request_delay: Delay between requests in seconds (default: 1.0)
            timeout: Request timeout in seconds (default: 30)
        """
        self.request_delay = request_delay
        self.timeout = timeout
        self.last_request_time = 0.0
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
            "Content-Type": "application/json",
            "Referer": "https://www.kap.org.tr/tr",
        })
    
    def _enforce_rate_limit(self):
        """Enforce rate limiting between requests."""
        elapsed = time.time() - self.last_request_time
        if elapsed < self.request_delay:
            time.sleep(self.request_delay - elapsed)
        self.last_request_time = time.time()
    
    def _post_criteria(self, path: str, payload: Dict, max_retries: int = 2) -> List[Dict]:
        """POST a byCriteria query and return its rows.
        
        Raises:
            KapApiError: If no valid answer was received after all retries
        """
        error = ""
        for attempt in range(max_retries + 1):
            if attempt:
                time.sleep(5 * attempt)
            self._enforce_rate_limit()
            try:
                response = self.session.post(
                    f"{self.root_url}{path}",
                    json=payload,
                    timeout=self.timeout
                )
                if response.ok:
                    data = response.json()
                    if isinstance(data, list):
                        return data
                    error = f"unexpected response: {str(data)[:200]}"
                else:
                    error = f"HTTP {response.status_code}"
            except (requests.RequestException, ValueError) as e:
                error = str(e)
            logger.warning(f"KAP query {path} failed (attempt {attempt + 1}/{max_retries + 1}): {error}")
        raise KapApiError(f"KAP query {path} failed: {error}")
    
    def _query_range(self, path: str, payload: Dict, from_date: str, to_date: str) -> List[Dict]:
        """Query a date range in windows, splitting any window that hits the row cap."""
        start = datetime.strptime(from_date, "%Y-%m-%d").date()
        end = datetime.strptime(to_date, "%Y-%m-%d").date()
        
        # Newest window first, so that callers using a limit get the latest rows
        windows = []
        while start <= end:
            window_end = min(start + timedelta(days=MAX_WINDOW_DAYS - 1), end)
            windows.append((start, window_end))
            start = window_end + timedelta(days=1)
        
        rows = {}
        while windows:
            window_start, window_end = windows.pop()
            data = self._post_criteria(path, {
                **payload,
                "fromDate": window_start.isoformat(),
                "toDate": window_end.isoformat(),
            })
            if len(data) >= MAX_RESULTS_PER_QUERY:
                if window_start < window_end:
                    middle = window_start + (window_end - window_start) // 2
                    windows.append((window_start, middle))
                    windows.append((middle + timedelta(days=1), window_end))
                    continue
                logger.warning(f"KAP row cap reached for the single day {window_start}, some rows are missing")
            for item in data:
                rows[item.get("disclosureIndex")] = item
        return list(rows.values())
    
    def fetch_fund_announcements(
        self,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        fund_type_list: Optional[List[str]] = None,
        limit: Optional[int] = None,
        fetch_attachments: bool = False
    ) -> List[Dict]:
        """Fetch fund announcements from KAP API.
        
        Args:
            from_date: Start date in YYYY-MM-DD format (default: 365 days ago)
            to_date: End date in YYYY-MM-DD format (default: today)
            fund_type_list: List of fund types (e.g., ["YF"], ["BYF"], etc.)
            limit: Maximum number of announcements to return (None = all)
            fetch_attachments: Whether to fetch attachment URLs (default: False)
        
        Returns:
            List of fund announcement dictionaries
        
        Raises:
            KapApiError: If KAP could not be queried
        """
        # Set default dates if not provided
        if to_date is None:
            to_date = datetime.now().strftime("%Y-%m-%d")
        if from_date is None:
            from_date = (datetime.now() - timedelta(days=365)).strftime("%Y-%m-%d")
        
        if fund_type_list is None:
            fund_type_list = ["YF"]  # Default to Yatırım Fonları
        
        payload = {
            "mkkMemberOidList": [],
            "fundOidList": [],
            "passiveFundOidList": [],
            "disclosureClass": "",
            "isLate": "",
            "subjectList": [],
            "discIndex": [],
            "fromSrc": False,
            "srcCategory": ""
        }
        
        # KAP only applies the first entry of fundTypeList, so each type needs its own query
        data = []
        for fund_type in fund_type_list:
            data.extend(self._query_range(
                "/tr/api/disclosure/funds/byCriteria",
                {**payload, "fundTypeList": [fund_type]},
                from_date,
                to_date
            ))
        data.sort(key=lambda item: item.get("disclosureIndex") or 0, reverse=True)
        announcements = self._parse_fund_announcements(data, limit, fetch_attachments)
        logger.info(f"Fetched {len(announcements)} fund announcements from API")
        return announcements
    
    def _parse_fund_announcements(self, data: list, limit: Optional[int], fetch_attachments: bool = False) -> List[Dict]:
        """Parse fund announcement API response.
        
        Args:
            data: API response JSON (list of items)
            limit: Maximum number of announcements to return
            fetch_attachments: Whether to fetch attachment URLs
        
        Returns:
            List of fund announcement dictionaries
        """
        announcements = []
        
        items = data[:limit] if limit else data
        
        for item in items:
            ann = self._extract_fund_announcement(item, fetch_attachments)
            if ann:
                announcements.append(ann)
        
        return announcements
    
    def _extract_fund_announcement(self, item: dict, fetch_attachments: bool = False) -> Optional[Dict]:
        """Extract fund announcement data from API item.
        
        Args:
            item: API response item
            fetch_attachments: Whether to fetch attachment URLs
        
        Returns:
            Fund announcement dictionary or None
        """
        try:
            disclosure_index = item.get("disclosureIndex")
            if not disclosure_index:
                return None
            
            # Get detail PDF URL
            detail_pdf_url = f"{self.root_url}/tr/api/BildirimPdf/{disclosure_index}"
            
            # Check for attachments
            attachment_count = item.get("attachmentCount") or 0
            has_attachment = attachment_count > 0
            attachment_pdf_urls = []
            
            if has_attachment and fetch_attachments:
                # Fetch attachment URLs from detail page
                attachment_pdf_urls = self._fetch_attachment_urls(str(disclosure_index))
            
            # Extract related stocks
            related_companies = _split_codes(item.get("relatedStocks"))
            
            announcement = {
                "announcement_id": str(disclosure_index),
                "date_time": item.get("publishDate"),
                "fund_code": item.get("fundCode"),
                "fund_name": item.get("kapTitle"),
                "subject": item.get("subject"),
                "summary": item.get("summary"),
                "related_stocks": related_companies,
                "has_attachment": has_attachment,
                "attachment_count": attachment_count,
                "detail_pdf_url": detail_pdf_url,
                "attachment_pdf_urls": attachment_pdf_urls,
            }
            
            return announcement
            
        except Exception as e:
            logger.error(f"Error extracting fund announcement from API item: {e}")
            return None
    
    def fetch_company_announcements(
        self,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        member_type: str = "IGS",
        limit: Optional[int] = None,
        fetch_attachments: bool = False
    ) -> List[Dict]:
        """Fetch company announcements from KAP API.
        
        Args:
            from_date: Start date in YYYY-MM-DD format (default: 365 days ago)
            to_date: End date in YYYY-MM-DD format (default: today)
            member_type: Member type (default: "IGS" - İşletmeler Genel Sınıfı)
            limit: Maximum number of announcements to return (None = all)
            fetch_attachments: Whether to fetch attachment URLs (default: False)
        
        Returns:
            List of company announcement dictionaries
        
        Raises:
            KapApiError: If KAP could not be queried
        """
        # Set default dates if not provided
        if to_date is None:
            to_date = datetime.now().strftime("%Y-%m-%d")
        if from_date is None:
            from_date = (datetime.now() - timedelta(days=365)).strftime("%Y-%m-%d")
        
        payload = {
            "memberType": member_type,
            "mkkMemberOidList": [],
            "inactiveMkkMemberOidList": [],
            "disclosureClass": "",
            "subjectList": [],
            "isLate": "",
            "mainSector": "",
            "sector": "",
            "subSector": "",
            "marketOid": "",
            "index": "",
            "bdkReview": "",
            "bdkMemberOidList": [],
            "year": "",
            "term": "",
            "ruleType": "",
            "period": "",
            "fromSrc": False,
            "srcCategory": "",
            "disclosureIndexList": []
        }
        
        data = self._query_range("/tr/api/disclosure/members/byCriteria", payload, from_date, to_date)
        announcements = self._parse_company_announcements(data, limit, fetch_attachments)
        logger.info(f"Fetched {len(announcements)} company announcements from API")
        return announcements
    
    def _parse_company_announcements(self, data: list, limit: Optional[int], fetch_attachments: bool = False) -> List[Dict]:
        """Parse company announcement API response.
        
        Args:
            data: API response JSON (list of items)
            limit: Maximum number of announcements to return
            fetch_attachments: Whether to fetch attachment URLs
        
        Returns:
            List of announcement dictionaries
        """
        announcements = []
        
        items = data[:limit] if limit else data
        
        for item in items:
            ann = self._extract_company_announcement(item, fetch_attachments)
            if ann:
                announcements.append(ann)
        
        return announcements
    
    def _extract_company_announcement(self, item: dict, fetch_attachments: bool = False) -> Optional[Dict]:
        """Extract company announcement data from API item.
        
        Args:
            item: API response item
            fetch_attachments: Whether to fetch attachment URLs
        
        Returns:
            Announcement dictionary or None
        """
        try:
            disclosure_index = item.get("disclosureIndex")
            if not disclosure_index:
                return None
            
            # Get detail PDF URL
            detail_pdf_url = f"{self.root_url}/tr/api/BildirimPdf/{disclosure_index}"
            
            # Check for attachments
            attachment_count = item.get("attachmentCount") or 0
            has_attachment = attachment_count > 0
            attachment_pdf_urls = []
            
            if has_attachment and fetch_attachments:
                # Fetch attachment URLs from detail page
                attachment_pdf_urls = self._fetch_attachment_urls(str(disclosure_index))
            
            # Extract company code from stockCodes (string field)
            stock_codes = _split_codes(item.get("stockCodes"))
            company_code = stock_codes[0] if stock_codes else None
            
            # Extract related companies from relatedStocks
            related_companies = _split_codes(item.get("relatedStocks"))
            
            announcement = {
                "announcement_id": str(disclosure_index),
                "date_time": item.get("publishDate"),
                "company_code": company_code,
                "company_name": item.get("kapTitle"),
                "subject": item.get("subject"),
                "summary": item.get("summary"),
                "related_companies": related_companies,
                "has_attachment": has_attachment,
                "attachment_count": attachment_count,
                "detail_pdf_url": detail_pdf_url,
                "attachment_pdf_urls": attachment_pdf_urls,
            }
            
            return announcement
            
        except Exception as e:
            logger.error(f"Error extracting company announcement from API item: {e}")
            return None
    
    def _fetch_attachment_urls_from_api(self, announcement_id: str) -> List[str]:
        """Read attachment URLs from the JSON detail endpoint (empty list if unavailable)."""
        self._enforce_rate_limit()
        try:
            response = self.session.get(
                f"{self.root_url}/tr/api/notification/attachment-detail/{announcement_id}",
                timeout=self.timeout
            )
            response.raise_for_status()
            data = response.json()
        except (requests.RequestException, ValueError) as e:
            logger.debug(f"Attachment detail unavailable for announcement {announcement_id}: {e}")
            return []
        
        urls = []
        for detail in data if isinstance(data, list) else [data]:
            attachments = detail.get("attachments") if isinstance(detail, dict) else None
            for attachment in attachments or []:
                if attachment.get("objId"):
                    urls.append(f"{self.root_url}/tr/api/file/download/{attachment['objId']}")
        return urls
    
    def _fetch_attachment_urls(self, announcement_id: str, max_retries: int = 2) -> List[str]:
        """Fetch all PDF attachment URLs from announcement detail page.
        
        Args:
            announcement_id: Announcement ID (numeric, e.g., "1524030")
            max_retries: Maximum number of retry attempts on error (default: 2)
        
        Returns:
            List of PDF attachment URLs (empty list if none found)
        """
        attachment_urls = self._fetch_attachment_urls_from_api(announcement_id)
        if attachment_urls:
            return attachment_urls
        
        # Fall back to the links on the announcement page
        url = f"{self.root_url}/tr/Bildirim/{announcement_id}"
        
        for attempt in range(max_retries + 1):
            try:
                self._enforce_rate_limit()
                
                response = self.session.get(url, timeout=self.timeout)
                
                # Check for rate limiting (429 Too Many Requests)
                if response.status_code == 429:
                    retry_after = int(response.headers.get("Retry-After", 120))
                    logger.warning(
                        f"Rate limited (429) for announcement {announcement_id}. "
                        f"Waiting {retry_after} seconds before retry (attempt {attempt + 1}/{max_retries + 1})"
                    )
                    if attempt < max_retries:
                        time.sleep(retry_after)
                        continue
                    else:
                        logger.error(f"Max retries reached for announcement {announcement_id} due to rate limiting")
                        return []
                
                response.raise_for_status()
                
                soup = BeautifulSoup(response.text, 'lxml')
                
                # Find "Bildirim Ekleri" section - look for text containing this
                # The section usually has a heading or label with "Bildirim Ekleri"
                attachment_text = soup.find(string=re.compile(r'Bildirim Ekleri', re.I))
                if attachment_text:
                    # Find parent container
                    parent = attachment_text.find_parent()
                    # Navigate up to find the container with links
                    while parent:
                        # Look for download links in this parent and its children
                        links = parent.find_all('a', href=True)
                        for link in links:
                            href = link.get('href', '')
                            # Check if it's a download link
                            if '/api/file/download/' in href:
                                # Make absolute URL
                                if not href.startswith('http'):
                                    href = urljoin(self.root_url, href)
                                if href not in attachment_urls:  # Avoid duplicates
                                    attachment_urls.append(href)
                        # Try parent's parent
                        parent = parent.find_parent()
                
                # Alternative: search entire page for download links (more aggressive)
                # Also check for data attributes or script tags that might contain URLs
                download_links = soup.find_all('a', href=re.compile(r'/api/file/download/'))
                for link in download_links:
                    href = link.get('href', '')
                    if not href.startswith('http'):
                        href = urljoin(self.root_url, href)
                    if href not in attachment_urls:  # Avoid duplicates
                        attachment_urls.append(href)
                
                # Last resort: search in raw HTML for download URLs
                if not attachment_urls:
                    html_text = response.text
                    download_matches = re.findall(r'/api/file/download/[a-zA-Z0-9]+', html_text)
                    for match in download_matches:
                        href = match
                        if not href.startswith('http'):
                            href = urljoin(self.root_url, href)
                        if href not in attachment_urls:  # Avoid duplicates
                            attachment_urls.append(href)
                
                if attachment_urls:
                    logger.info(f"Found {len(attachment_urls)} attachment PDF URL(s) for announcement {announcement_id}")
                else:
                    logger.debug(f"No attachment found for announcement {announcement_id}")
                
                return attachment_urls
                
            except Exception as e:
                error_msg = str(e).lower()
                is_rate_limit_error = any(keyword in error_msg for keyword in [
                    'rate limit', '429', 'too many requests', 'blocked', 'robot check'
                ])
                
                if is_rate_limit_error and attempt < max_retries:
                    wait_time = 120  # 2 minutes
                    logger.warning(
                        f"Rate limiting detected for announcement {announcement_id}. "
                        f"Waiting {wait_time} seconds before retry (attempt {attempt + 1}/{max_retries + 1})"
                    )
                    time.sleep(wait_time)
                    continue
                elif attempt < max_retries:
                    logger.warning(
                        f"Error fetching attachment URLs for {announcement_id} (attempt {attempt + 1}/{max_retries + 1}): {e}. "
                        f"Retrying in 5 seconds..."
                    )
                    time.sleep(5)
                    continue
                else:
                    logger.error(f"Error fetching attachment URLs for {announcement_id} after {max_retries + 1} attempts: {e}")
                    return []
        
        return []
