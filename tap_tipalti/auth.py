"""OAuth client credentials; tokens are shared within a tap, not across tenants."""

import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import requests
from hotglue_etl_exceptions import InvalidCredentialsError  # type: ignore[import-untyped]
from hotglue_singer_sdk.authenticators import OAuthAuthenticator

if TYPE_CHECKING:
    from tap_tipalti.tap import TapTipalti


class TipaltiAuthenticator(OAuthAuthenticator):
    _tap: "TapTipalti"

    def update_access_token_locally(self):
        """Bound the SDK's otherwise unbounded client-credentials request."""
        request_time = datetime.now(timezone.utc)
        response = requests.post(
            self.auth_endpoint,
            data=self.oauth_request_payload,
            auth=self.request_auth(),
            timeout=(10, 60),
        )
        if not response.ok:
            raise InvalidCredentialsError(f"Tipalti OAuth failed with HTTP {response.status_code}")
        token = response.json()
        self.access_token = token["access_token"]
        expires_in = token.get("expires_in", self._default_expiration)
        self.expires_in = (
            None if expires_in is None else int(expires_in) + int(request_time.timestamp())
        )
        self.last_refreshed = request_time
        self._tap._config.update(access_token=self.access_token, expires_in=self.expires_in)
        if token.get("refresh_token"):
            self._tap._config["refresh_token"] = token["refresh_token"]
        if self._tap.config_file is not None:
            with open(self._tap.config_file, "w") as config_file:
                json.dump(self._tap._config, config_file, indent=4)

    @property
    def oauth_request_body(self):
        return {
            "scope": self.config["scope"],
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "grant_type": "client_credentials",
        }
