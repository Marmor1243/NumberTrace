"""Loads the data-driven service registry and migration guides (app/data/*.json).

Adding a service or a guide is a data change: edit the JSON, no code. Guides are validated on load so an
unverified guide can never smuggle in a link, and no URL can point outside the vendor's own domains.
"""

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

DATA = Path(__file__).resolve().parent.parent / "data"
IMPORTANCE = ("critical", "high", "medium", "low")
IMPORTANCE_RANK = {name: i for i, name in enumerate(IMPORTANCE)}


@dataclass(frozen=True)
class Category:
    id: str
    label: str
    importance: str
    why: str


@dataclass(frozen=True)
class KnownService:
    domain: str
    name: str
    category: Category
    guide: str | None


class RegistryError(ValueError):
    pass


def _host_ok(url: str, domains: list[str]) -> bool:
    parts = urlparse(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(host == d or host.endswith("." + d) for d in domains)


def validate_guide(gid: str, g: dict) -> None:
    urls = [u for u in (g.get("settings_url"), g.get("help_url")) if u]
    if not g.get("verified"):
        if urls:
            raise RegistryError(f"unverified guide {gid} must not carry URLs")
        return
    if not g.get("verified_on") or not g.get("steps"):
        raise RegistryError(f"verified guide {gid} needs verified_on and steps")
    for u in urls:
        if not _host_ok(u, g.get("official_domains", [])):
            raise RegistryError(f"guide {gid}: {u} is not an https URL on the vendor's own domain")


@lru_cache(maxsize=1)
def _load() -> tuple[dict[str, Category], dict[str, KnownService], dict[str, dict]]:
    reg = json.loads((DATA / "service_registry.json").read_text(encoding="utf-8"))
    cats = {k: Category(k, v["label"], v["importance"], v["why"]) for k, v in reg["categories"].items()}
    guides = json.loads((DATA / "guides.json").read_text(encoding="utf-8"))
    guide_map = guides["guides"]
    for gid, g in guide_map.items():
        validate_guide(gid, g)
    services: dict[str, KnownService] = {}
    for cat_id, entries in reg["services"].items():
        if cat_id not in cats:
            raise RegistryError(f"unknown category {cat_id}")
        for domain, e in entries.items():
            if e.get("guide") and e["guide"] not in guide_map:
                raise RegistryError(f"{domain}: unknown guide {e['guide']}")
            services[domain] = KnownService(domain, e["name"], cats[cat_id], e.get("guide"))
    return cats, services, {"verification_note": guides.get("verification_note", ""), **{"guides": guide_map}}


def categories() -> dict[str, Category]:
    return _load()[0]


def lookup(domain: str) -> KnownService | None:
    """Exact registrable domain, then parent domains (e.g. mail.example.com -> example.com)."""
    services = _load()[1]
    parts = domain.lower().split(".")
    for i in range(len(parts) - 1):
        hit = services.get(".".join(parts[i:]))
        if hit:
            return hit
    return None


def guide_id_for(domain: str) -> str:
    """The specific guide if there is one, otherwise a clearly unverified generic one."""
    known = lookup(domain)
    if known and known.guide:
        return known.guide
    return "generic_banking" if known and known.category.id == "banking" else "generic"


def all_guides() -> dict:
    data = _load()[2]
    return {
        "verification_note": data["verification_note"],
        "guides": [{"id": gid, **{k: v for k, v in g.items()}} for gid, g in data["guides"].items()],
    }


def get_guide(gid: str) -> dict | None:
    g = _load()[2]["guides"].get(gid)
    return {"id": gid, **g} if g else None
