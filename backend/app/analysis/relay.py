"""Mail forwarded through a privacy relay (Apple "Sign in with Apple" / Hide My Email) carries the RELAY's domain in the
technical sender address, not the service's. Filing it under that domain invents a service ("Appleid") and hides the
real one ("Vinted").

Attribution here is conservative and explainable. The relay's domain is never an account service. The originating
service is accepted only when independent signals agree, and is otherwise reported as unresolved (no service is created):

  * encoded sender: Apple rewrites the original envelope sender into the relay address, e.g.
    ``noreply_at_vinted_de_<random>@privaterelay.appleid.com``. The tokens after ``_at_`` are only a *candidate* domain.
  * display name: ``Vinted-Team``. Spoofable, so it can only confirm a candidate, never create one.

Accepted: a candidate that is a known service (registry / name table) and is not contradicted by the display name, or any
candidate that the display name independently names. Everything else is "unresolved". Pure functions, no I/O, linear time.
"""

import re
from dataclasses import dataclass

from app.services import registry

# Technical relay hosts -> relay id. The relay domain is a transport, never an account service.
RELAY_HOSTS = {"privaterelay.appleid.com": "apple_private_relay"}
RELAY_LABEL = {"apple_private_relay": "Apple Private Relay"}
# Registrable domains that only ever appear as the relay's technical domain (rows stored under them are suspect).
INTERMEDIARY_DOMAINS = {"appleid.com": "apple_private_relay"}

_GENERIC_WORDS = {
    "team", "support", "service", "kundenservice", "noreply", "no", "reply", "info", "mail", "news", "newsletter",
    "hello", "hallo", "kontakt", "contact", "the", "das", "der", "die", "notifications", "benachrichtigung", "online",
    "account", "konto", "security", "sicherheit", "app", "de", "com", "gmbh", "ltd", "inc",
}
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_HOSTLABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
_TLD = re.compile(r"^[a-z]{2,6}$")
_MAX_TOKENS = 12


def relay_for_host(host: str) -> str | None:
    host = host.lower().rstrip(".")
    for relay_host, relay in RELAY_HOSTS.items():
        if host == relay_host or host.endswith("." + relay_host):
            return relay
    return None


@dataclass(frozen=True)
class Resolution:
    domain: str | None  # resolved registrable domain, or None = unresolved
    signals: tuple[str, ...] = ()  # which independent signals agreed
    reason: str = ""  # machine code: confirmed | encoded_only | no_encoding | not_known | contradicted | ambiguous


def display_tokens(display_name: str) -> list[str]:
    """Meaningful words of a display name ("Vinted-Team" -> ["vinted"])."""
    words = _TOKEN_RE.findall(display_name.lower()[:120])
    return [w for w in words if w not in _GENERIC_WORDS and len(w) >= 3]


def _candidates(local_part: str) -> list[str]:
    """Candidate domains encoded after "_at_" ("noreply_at_vinted_de_x1y2" -> vinted.de, ...). Candidates only."""
    tokens = local_part.lower()[:200].split("_")[:_MAX_TOKENS]
    try:
        at = tokens.index("at", 1)
    except ValueError:
        return []
    rest = [t for t in tokens[at + 1 :] if t]
    out: list[str] = []
    for k in (2, 3):  # label.tld or label.sld.tld; later tokens are Apple's random suffix
        if len(rest) < k:
            break
        labels = rest[:k]
        if all(_HOSTLABEL.match(label) for label in labels) and _TLD.match(labels[-1]):
            out.append(".".join(labels))
    return out


def _known(domain: str) -> bool:
    from app.analysis.domains import KNOWN_DOMAINS  # local import: domains imports this module

    return domain in KNOWN_DOMAINS or registry.lookup(domain) is not None


def _label(domain: str) -> str:
    return domain.split(".")[0]


def resolve(display_name: str, local_part: str) -> Resolution:
    """Which service sent this relayed mail? Never guesses from the display name alone."""
    cands = _candidates(local_part)
    if not cands:
        return Resolution(None, (), "no_encoding")
    toks = display_tokens(display_name)
    known = [c for c in cands if _known(c)]
    if known:
        domain = known[0]
        if not toks:
            return Resolution(domain, ("encoded_sender",), "encoded_only")
        name = (registry.lookup(domain).name.lower() if registry.lookup(domain) else "")
        name_tokens = set(_TOKEN_RE.findall(name))
        if _label(domain) in toks or name_tokens & set(toks):
            return Resolution(domain, ("encoded_sender", "display_name"), "confirmed")
        return Resolution(None, (), "contradicted")  # the sender name says something else: possible spoof, stay unknown
    # Unknown vendor: the display name must independently name the very same label as the encoded sender.
    plain = cands[0]
    if _label(plain) in toks:
        return Resolution(plain, ("encoded_sender", "display_name"), "confirmed")
    return Resolution(None, (), "not_known")
