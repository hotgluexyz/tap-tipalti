"""Tipalti REST transport and cursor pagination."""

import random
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from functools import wraps
from typing import TYPE_CHECKING

from hotglue_singer_sdk.exceptions import RetriableAPIError
from hotglue_singer_sdk.streams import RESTStream

if TYPE_CHECKING:
    from tap_tipalti.tap import TapTipalti


class TipaltiStream(RESTStream):
    _tap: "TapTipalti"
    records_jsonpath = "$.items[*]"
    primary_keys = ["id"]  # noqa: RUF012 - SDK class default also supports instance writes.

    @property
    def url_base(self):
        return self.config["api_url"].rstrip("/")

    @property
    def authenticator(self):
        return self._tap.authenticator

    def get_next_page_token(self, response, previous_token):
        page = response.json().get("pageInfo") or {}
        if not page.get("hasNextPage"):
            return None
        cursor = page.get("nextPageCursor")
        if not cursor:
            raise ValueError("Tipalti reports another page without a nextPageCursor")
        return cursor

    def get_url_params(self, context, next_page_token):
        params = {"page-size": self.config["page_size"]}
        if next_page_token is not None:
            params["page-cursor"] = next_page_token
        return params

    def request_decorator(self, func):
        """Bound retries and honor Retry-After without logging authenticated requests."""

        @wraps(func)
        def request(*args, **kwargs):
            for attempt in range(5):
                try:
                    return func(*args, **kwargs)
                except self.backoff_exceptions() as error:
                    if attempt == 4:
                        raise
                    delay = random.uniform(0, 2 ** (attempt + 1))
                    if isinstance(error, RetriableAPIError) and error.response is not None:
                        retry_after = error.response.headers.get("Retry-After")
                        if retry_after:
                            try:
                                delay = max(0, float(retry_after))
                            except ValueError:
                                try:
                                    retry_date = parsedate_to_datetime(retry_after)
                                except ValueError:
                                    pass  # Malformed headers retain the jitter delay.
                                else:
                                    if retry_date.tzinfo is None:
                                        retry_date = retry_date.replace(tzinfo=timezone.utc)
                                    delay = max(
                                        0, (retry_date - datetime.now(timezone.utc)).total_seconds()
                                    )
                    self.logger.warning("Retrying %s in %.1f seconds", self.name, delay)
                    time.sleep(delay)

        return request
