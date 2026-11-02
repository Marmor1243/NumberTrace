"""Official account-settings pages, hand-verified. Deliberately tiny.

Rules for adding an entry: it must be the vendor's own https URL for security/phone settings, checked by a
human in a browser. NumberTrace never guesses or builds settings URLs, and never changes anything on a service.
"""

SETTINGS_URLS: dict[str, str] = {
    "google.com": "https://myaccount.google.com/phone",
    "microsoft.com": "https://account.microsoft.com/security",
    "apple.com": "https://account.apple.com/",
    "github.com": "https://github.com/settings/security",
    "paypal.com": "https://www.paypal.com/myaccount/settings/",
    "paypal.de": "https://www.paypal.com/myaccount/settings/",
}


def settings_url(domain: str) -> str | None:
    """Only domains in the hand-verified table above: a guide's settings_url is checked against it by a test."""
    return SETTINGS_URLS.get(domain)
