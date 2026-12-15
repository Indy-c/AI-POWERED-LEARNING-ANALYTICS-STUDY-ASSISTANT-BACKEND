import logging

import pytest


@pytest.mark.parametrize(("request_path", "logged_path"), [
    ("/auth/google/callback?code=fake-code&state=fake-state", "/auth/google/callback"),
    ("/analytics/study?document_id=4", "/analytics/study?document_id=4"),
])
def test_access_log_redacts_only_google_callback_queries(request_path, logged_path):
    from app.core.access_logging import RedactGoogleCallbackQuery

    record = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:12345", "GET", request_path, "1.1", 303),
        exc_info=None,
    )

    assert RedactGoogleCallbackQuery().filter(record) is True
    assert record.getMessage() == f'127.0.0.1:12345 - "GET {logged_path} HTTP/1.1" 303'