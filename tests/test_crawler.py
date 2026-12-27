"""Tests for KAP crawler."""

import pytest
from unittest.mock import Mock, patch

import kap.crawler
from kap import Crawler, KapApiError


@pytest.fixture(autouse=True)
def no_sleep():
    """Do not wait for rate limits and retries in tests."""
    with patch("kap.crawler.time.sleep"):
        yield


def json_response(data, ok=True, status_code=200):
    response = Mock(ok=ok, status_code=status_code)
    response.json.return_value = data
    return response


class TestCrawler:
    """Test cases for Crawler class."""
    
    def test_crawler_initialization(self):
        """Test crawler initialization."""
        crawler = Crawler(request_delay=1.0, timeout=30)
        assert crawler.request_delay == 1.0
        assert crawler.timeout == 30
        assert crawler.session is not None
        assert crawler.root_url == "https://www.kap.org.tr"
    
    def test_fetch_fund_announcements(self):
        """Test fetching fund announcements."""
        # Mock API response
        mock_response = Mock()
        mock_response.ok = True
        mock_response.json.return_value = [
            {
                "publishDate": "05.12.2025 22:17:35",
                "fundCode": "PDF",
                "kapTitle": "TEST FUND",
                "summary": "Test summary",
                "subject": "Test subject",
                "disclosureIndex": 1524023,
                "relatedStocks": None,
                "attachmentCount": 0
            }
        ]
        crawler = Crawler()
        crawler.session = Mock()
        crawler.session.post.return_value = mock_response
        announcements = crawler.fetch_fund_announcements(
            from_date="2024-12-06",
            to_date="2025-12-06",
            limit=1
        )
        
        assert len(announcements) == 1
        assert announcements[0]['fund_code'] == "PDF"
        assert announcements[0]['announcement_id'] == "1524023"
    
    def test_fetch_company_announcements(self):
        """Test fetching company announcements."""
        # Mock API response
        mock_response = Mock()
        mock_response.ok = True
        mock_response.json.return_value = [
            {
                "publishDate": "06.12.2025 14:29:07",
                "kapTitle": "TEST COMPANY A.Ş.",
                "stockCodes": "TEST",
                "summary": "Test summary",
                "subject": "Test subject",
                "disclosureIndex": 1524033,
                "relatedStocks": None,
                "attachmentCount": 0
            }
        ]
        crawler = Crawler()
        crawler.session = Mock()
        crawler.session.post.return_value = mock_response
        announcements = crawler.fetch_company_announcements(
            from_date="2024-12-06",
            to_date="2025-12-06",
            limit=1
        )
        
        assert len(announcements) == 1
        assert announcements[0]['company_code'] == "TEST"
        assert announcements[0]['announcement_id'] == "1524033"
    
    def test_extract_fund_announcement(self):
        """Test fund announcement extraction."""
        crawler = Crawler()
        item = {
            "publishDate": "05.12.2025 22:17:35",
            "fundCode": "PDF",
            "kapTitle": "TEST FUND",
            "summary": "Test summary",
            "subject": "Test subject",
            "disclosureIndex": 1524023,
            "relatedStocks": None,
            "attachmentCount": 0
        }
        
        ann = crawler._extract_fund_announcement(item)
        assert ann is not None
        assert ann['fund_code'] == "PDF"
        assert ann['fund_name'] == "TEST FUND"
        assert ann['announcement_id'] == "1524023"
        assert ann['has_attachment'] is False
    
    def test_extract_company_announcement(self):
        """Test company announcement extraction."""
        crawler = Crawler()
        item = {
            "publishDate": "06.12.2025 14:29:07",
            "kapTitle": "TEST COMPANY A.Ş.",
            "stockCodes": "TEST",
            "summary": "Test summary",
            "subject": "Test subject",
            "disclosureIndex": 1524033,
            "relatedStocks": None,
            "attachmentCount": 0
        }
        
        ann = crawler._extract_company_announcement(item)
        assert ann is not None
        assert ann['company_code'] == "TEST"
        assert ann['company_name'] == "TEST COMPANY A.Ş."
        assert ann['announcement_id'] == "1524033"
        assert ann['has_attachment'] is False
    
    @pytest.mark.parametrize("response", [
        json_response(None, ok=False, status_code=503),
        json_response({"message": "blocked"}),
    ])
    def test_failed_query_raises(self, response):
        """A KAP failure must not look like an empty result."""
        crawler = Crawler()
        crawler.session = Mock()
        crawler.session.post.return_value = response
        with pytest.raises(KapApiError):
            crawler.fetch_fund_announcements(from_date="2025-12-01", to_date="2025-12-02")
    
    def test_query_is_retried(self):
        """A temporary failure is retried."""
        crawler = Crawler()
        crawler.session = Mock()
        crawler.session.post.side_effect = [
            json_response(None, ok=False, status_code=503),
            json_response([{"disclosureIndex": 1}]),
        ]
        assert len(crawler.fetch_fund_announcements(from_date="2025-12-01", to_date="2025-12-02")) == 1
    
    def test_capped_window_is_split(self, monkeypatch):
        """All rows are returned when a range holds more rows than KAP returns at once."""
        monkeypatch.setattr(kap.crawler, "MAX_RESULTS_PER_QUERY", 5)
        rows = {f"2025-{month:02d}-{day:02d}": month * 100 + day for month in (11, 12) for day in range(1, 31)}
        
        def post(url, json, timeout):
            matching = [{"disclosureIndex": index} for day, index in rows.items()
                        if json["fromDate"] <= day <= json["toDate"]]
            return json_response(matching[:5])
        
        crawler = Crawler()
        crawler.session = Mock()
        crawler.session.post.side_effect = post
        announcements = crawler.fetch_company_announcements(from_date="2025-11-01", to_date="2025-12-31")
        assert {int(a["announcement_id"]) for a in announcements} == set(rows.values())
        assert len(announcements) == len(rows)
    
    def test_each_fund_type_is_queried(self):
        """KAP ignores all but the first fund type of a query."""
        ids = {"YF": 1, "EYF": 2, "BYF": 3}
        crawler = Crawler()
        crawler.session = Mock()
        crawler.session.post.side_effect = lambda url, json, timeout: json_response(
            [{"disclosureIndex": ids[json["fundTypeList"][0]]}]
        )
        announcements = crawler.fetch_fund_announcements(
            from_date="2025-12-01", to_date="2025-12-02", fund_type_list=["YF", "EYF", "BYF"]
        )
        assert [a["announcement_id"] for a in announcements] == ["3", "2", "1"]
    
    def test_null_attachment_count_and_related_codes(self):
        """Null counts are kept as 0 and combined codes are split."""
        ann = Crawler()._extract_fund_announcement({
            "disclosureIndex": 1,
            "attachmentCount": None,
            "relatedStocks": "AFA, TCD",
        })
        assert ann["attachment_count"] == 0
        assert ann["related_stocks"] == ["AFA", "TCD"]
    
    def test_attachment_urls_from_api(self):
        """Attachment URLs come from the JSON detail endpoint."""
        crawler = Crawler()
        crawler.session = Mock()
        crawler.session.get.return_value = json_response([{"attachments": [{"objId": "abc", "fileName": "a.pdf"}]}])
        assert crawler._fetch_attachment_urls("1") == ["https://www.kap.org.tr/tr/api/file/download/abc"]
    
    def test_attachment_urls_fall_back_to_page(self):
        """The announcement page is used when the detail endpoint has no attachments."""
        crawler = Crawler()
        crawler.session = Mock()
        crawler.session.get.side_effect = [
            json_response([]),
            Mock(status_code=200, headers={}, text='<a href="/tr/api/file/download/abc">Ek</a>'),
        ]
        assert crawler._fetch_attachment_urls("1") == ["https://www.kap.org.tr/tr/api/file/download/abc"]
