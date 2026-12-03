"""OAuth client credentials; tokens are shared within a tap, not across tenants."""

from hotglue_singer_sdk.authenticators import OAuthAuthenticator


class TipaltiAuthenticator(OAuthAuthenticator):
    @property
    def oauth_request_body(self):
        return {
            "scope": self.config["scope"],
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "grant_type": "client_credentials",
        }
