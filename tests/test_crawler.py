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
    response = Mock(ok=ok, status_code=status_code, headers={})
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
        mock_response.status_code = 200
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
        crawler.session.request.return_value = mock_response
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
        mock_response.status_code = 200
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
        crawler.session.request.return_value = mock_response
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
        crawler.session.request.return_value = response
        with pytest.raises(KapApiError):
            crawler.fetch_fund_announcements(from_date="2025-12-01", to_date="2025-12-02")
    
    def test_query_is_retried(self):
        """A temporary failure is retried."""
        crawler = Crawler()
        crawler.session = Mock()
        crawler.session.request.side_effect = [
            json_response(None, ok=False, status_code=503),
            json_response([{"disclosureIndex": 1}]),
        ]
        assert len(crawler.fetch_fund_announcements(from_date="2025-12-01", to_date="2025-12-02")) == 1
    
    def test_capped_window_is_split(self, monkeypatch):
        """All rows are returned when a range holds more rows than KAP returns at once."""
        monkeypatch.setattr(kap.crawler, "MAX_RESULTS_PER_QUERY", 5)
        rows = {f"2025-{month:02d}-{day:02d}": month * 100 + day for month in (11, 12) for day in range(1, 31)}
        
        def post(method, url, json, timeout):
            matching = [{"disclosureIndex": index} for day, index in rows.items()
                        if json["fromDate"] <= day <= json["toDate"]]
            return json_response(matching[:5])
        
        crawler = Crawler()
        crawler.session = Mock()
        crawler.session.request.side_effect = post
        announcements = crawler.fetch_company_announcements(from_date="2025-11-01", to_date="2025-12-31")
        assert {int(a["announcement_id"]) for a in announcements} == set(rows.values())
        assert len(announcements) == len(rows)
    
    @pytest.fixture
    def capped_day(self, monkeypatch):
        """KAP with 4 members that publish 3 announcements each on one day, and a cap of 7 rows."""
        monkeypatch.setattr(kap.crawler, "MAX_RESULTS_PER_QUERY", 7)
        rows = [(f"m{member}", member * 10 + n) for member in range(4) for n in range(3)]
        
        def request(method, url, timeout, json=None):
            if method == "GET":
                members = ["m0", "m1", "m2"] if url.endswith("/A") else ["m3"]
                return json_response([{"mkkMemberOid": member} for member in members])
            wanted = json["mkkMemberOidList"]
            return json_response([{"disclosureIndex": i} for m, i in rows if not wanted or m in wanted][:7])
        
        crawler = Crawler()
        crawler.session = Mock()
        crawler.session.request.side_effect = request
        return crawler, {i for _, i in rows}
    
    def test_capped_day_is_split_by_member(self, capped_day):
        """A single day above the row cap is fetched per group of members."""
        crawler, expected = capped_day
        announcements = crawler.fetch_fund_announcements(from_date="2026-07-08", to_date="2026-07-08")
        # Index 0 has no valid announcement id
        assert {int(a["announcement_id"]) for a in announcements} == expected - {0}
        assert crawler.missing_ranges == []
    
    def test_incomplete_member_list_is_reported(self, capped_day):
        """Rows of a member outside the list show that the split day may be incomplete."""
        crawler, _ = capped_day
        crawler._member_oids["PYS"] = ["m1", "m2"]
        crawler.fetch_fund_announcements(from_date="2026-07-08", to_date="2026-07-08")
        assert [m["from_date"] for m in crawler.missing_ranges] == ["2026-07-08"]
    
    def test_waits_when_rate_limited(self):
        """A 429 answer is waited out."""
        crawler = Crawler()
        crawler.session = Mock()
        limited = json_response(None, ok=False, status_code=429)
        crawler.session.request.side_effect = [limited, limited, limited, json_response([{"disclosureIndex": 1}])]
        with patch("kap.crawler.time.sleep") as sleep:
            announcements = crawler.fetch_fund_announcements(from_date="2025-12-01", to_date="2025-12-02")
        assert len(announcements) == 1
        assert [call.args[0] for call in sleep.call_args_list].count(70) == 3
        assert crawler.missing_ranges == []
    
    def test_ranges_lost_to_rate_limit_are_reported(self):
        """Fetched windows are kept, and every window that was not fetched is listed."""
        def request(method, url, json, timeout):
            if json["toDate"] == "2025-12-31":
                return json_response([{"disclosureIndex": 1}])
            return json_response(None, ok=False, status_code=429)
        
        crawler = Crawler()
        crawler.session = Mock()
        crawler.session.request.side_effect = request
        announcements = crawler.fetch_company_announcements(from_date="2025-10-03", to_date="2025-12-31")
        assert len(announcements) == 1
        assert [(m["from_date"], m["to_date"]) for m in crawler.missing_ranges] == [
            ("2025-11-02", "2025-12-01"), ("2025-10-03", "2025-11-01"),
        ]
    
    def test_each_fund_type_is_queried(self):
        """KAP ignores all but the first fund type of a query."""
        ids = {"YF": 1, "EYF": 2, "BYF": 3}
        crawler = Crawler()
        crawler.session = Mock()
        crawler.session.request.side_effect = lambda method, url, json, timeout: json_response(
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
