from unittest.mock import MagicMock

import pytest

from infrastructure.core.config import Settings
from reporting import ci_report_excel, daily_report


def test_report_urls_keep_development_origins_out_of_production():
    settings = Settings.model_construct(ENVIRONMENT="development")
    assert settings.report_base_url() == settings.CORS_ORIGINS[0]
    settings.ENVIRONMENT = "production"
    assert settings.report_base_url() == ""

    settings.CORS_ORIGINS.extend(["*", "https://*.invalid", "https://legacy.example/"])
    assert settings.report_base_url() == "https://legacy.example"
    settings.DASHBOARD_PUBLIC_URL = "https://dashboard.example/app/"
    assert settings.report_base_url() == "https://dashboard.example/app"
    assert settings.report_base_url("https://ai.example") == "https://ai.example"
    assert settings.report_base_url("file:///invalid") == "https://dashboard.example/app"
    assert settings.DASHBOARD_PUBLIC_URL not in settings.CORS_ORIGINS


@pytest.mark.parametrize("base", ["", "https://dashboard.example/app"])
def test_report_links_in_email_and_excel(monkeypatch, base):
    settings = Settings.model_construct(ENVIRONMENT="production", DASHBOARD_PUBLIC_URL=base)
    monkeypatch.setattr(daily_report, "settings", settings)
    monkeypatch.setattr(ci_report_excel, "settings", settings)

    service = daily_report.DailyReportService(MagicMock())
    window = {
        "ci": {"total_runs": 0},
        "model": {"total_reports": 0},
        "github": {"pr_count": 0, "issue_count": 0, "commit_count": 0},
        "performance": {},
    }
    report = {
        "report_date": "2026-07-17",
        "yesterday": window,
        "last_week": window,
        "last_month": window,
    }
    for html in (
        service.build_email_html(report),
        service.build_ai_email_html("summary", report["report_date"]),
    ):
        if base:
            assert f'href="{base}"' in html
        else:
            assert "查看完整看板" not in html
            assert 'href=""' not in html

    link = ci_report_excel.CIDailyReportExcel._build_ai_report_link
    assert link({}) == ""
    assert link({"analysis_share_token": "sample"}) == (f"{base}/share/sample" if base else "")
