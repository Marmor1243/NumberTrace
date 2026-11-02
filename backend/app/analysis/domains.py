import re
from dataclasses import dataclass
from email.utils import parseaddr

from app.analysis.relay import RELAY_LABEL, relay_for_host, resolve

_MULTI_PART_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "com.au", "net.au", "co.jp", "co.nz", "com.br",
    "co.in", "com.tr", "co.za", "com.mx", "com.sg", "com.hk",
}

# Mailbox providers: mail *from* these is personal correspondence, not a service account.
PERSONAL_MAIL_DOMAINS = {
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com",
    "icloud.com", "me.com", "gmx.de", "gmx.net", "web.de", "t-online.de", "proton.me", "protonmail.com",
}

_KNOWN_NAMES = {
    "google.com": "Google", "amazon.com": "Amazon", "amazon.de": "Amazon", "paypal.com": "PayPal",
    "paypal.de": "PayPal", "facebookmail.com": "Facebook", "facebook.com": "Facebook",
    "instagram.com": "Instagram", "x.com": "X (Twitter)", "twitter.com": "X (Twitter)",
    "linkedin.com": "LinkedIn", "microsoft.com": "Microsoft", "apple.com": "Apple",
    "github.com": "GitHub", "ebay.com": "eBay", "ebay.de": "eBay", "netflix.com": "Netflix",
    "spotify.com": "Spotify", "whatsapp.com": "WhatsApp", "telegram.org": "Telegram",
    "dropbox.com": "Dropbox", "openai.com": "OpenAI", "dfb.de": "DFB", "x.ai": "X (xAI)", "duolingo.com": "Duolingo",
    "vodafone.com": "Vodafone", "vodafone.de": "Vodafone", "omaze.de": "Omaze", "uber.com": "Uber", "airbnb.com": "Airbnb", "ionos.de": "IONOS",
    "vinted.de": "Vinted", "vinted.com": "Vinted",
}
KNOWN_DOMAINS = frozenset(_KNOWN_NAMES)  # domains NumberTrace can name with confidence (also trusted for relay attribution)

_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


@dataclass(frozen=True)
class Sender:
    address: str
    domain: str  # registrable domain, e.g. "paypal.com"
    service_name: str
    is_personal: bool
    # Raw transport metadata is kept apart from the resolved service (never the full address of a relayed sender).
    via: str | None = None  # relay id (e.g. "apple_private_relay") when the mail came through a privacy relay
    via_domain: str | None = None  # the technical sender domain, e.g. "privaterelay.appleid.com"
    display_name: str = ""  # sender-controlled text: shown as a hint, never trusted on its own
    signals: tuple[str, ...] = ()  # independent signals that agreed on the service


def registrable_domain(host: str) -> str | None:
    host = host.strip().lower().rstrip(".")
    if len(host) > 253 or not _HOST_RE.match(host):
        return None
    labels = host.split(".")
    if len(labels) <= 2:
        return host
    tail2 = ".".join(labels[-2:])
    return ".".join(labels[-3:]) if tail2 in _MULTI_PART_SUFFIXES else tail2


def service_name_for(domain: str) -> str:
    if domain in _KNOWN_NAMES:
        return _KNOWN_NAMES[domain]
    labels = domain.split(".")
    label = labels[-3] if ".".join(labels[-2:]) in _MULTI_PART_SUFFIXES and len(labels) >= 3 else labels[0]
    return label.replace("-", " ").title()


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _clean_display(name: str) -> str:
    return _CONTROL.sub(" ", name).strip().strip('"')[:60]


def parse_sender_ex(from_header: str) -> tuple[Sender | None, str]:
    """(sender, status). status: "direct" | "relay_resolved" | "relay_unresolved" | "invalid".
    Mail from a privacy relay is attributed to the originating service only when independent signals agree
    (app.analysis.relay); otherwise there is no sender, because the relay itself is not an account service."""
    display, address = parseaddr(from_header[:1000])
    if address.count("@") != 1:
        return None, "invalid"
    local, host = address.split("@", 1)
    host = host.strip().lower().rstrip(".")
    relay = relay_for_host(host)
    if relay:
        res = resolve(display, local)
        if res.domain is None:
            return None, "relay_unresolved"
        domain = registrable_domain(res.domain)
        if domain is None:
            return None, "relay_unresolved"
        return Sender(address=f"(via {RELAY_LABEL.get(relay, relay)})", domain=domain, service_name=service_name_for(domain),
                      is_personal=domain in PERSONAL_MAIL_DOMAINS, via=relay, via_domain=host,
                      display_name=_clean_display(display), signals=res.signals), "relay_resolved"
    domain = registrable_domain(host)
    if domain is None:
        return None, "invalid"
    return Sender(address=address.lower(), domain=domain, service_name=service_name_for(domain),
                  is_personal=domain in PERSONAL_MAIL_DOMAINS), "direct"


def parse_sender(from_header: str) -> Sender | None:
    """Parse a From header. NOTE: the header is unauthenticated and can be spoofed."""
    return parse_sender_ex(from_header)[0]
