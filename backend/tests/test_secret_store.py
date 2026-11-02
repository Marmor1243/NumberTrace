"""M3: the provider-neutral SecretStore. Synthetic secrets and temporary directories only; nothing here can reach the real data
folder, the real Gmail tokens or the real phone-number file."""

import logging
import os

import pytest

from app.gmail.tokens import FilePermissionProtector, TokenProtectionError, default_protector
from app.security import (FileSecretStore, SecretRef, SecretStatus, SecretStoreUnavailable, SecretUnreadable, UnavailableProtector,
                          default_secret_protector, describe_protector)
from app.security import secret_store as module

SECRET = b"ya29.SYNTHETIC-REFRESH-TOKEN-1234567890"
REF = SecretRef("gmail", "box-1")


class XorProtector:
    """Test double that really transforms the bytes (so a file never contains the plaintext) and is portable."""

    name, encrypted, available = "test-xor", True, True

    def protect(self, data: bytes) -> bytes:
        return bytes(b ^ 0x5A for b in data)[::-1]

    def unprotect(self, data: bytes) -> bytes:
        if not data:
            raise TokenProtectionError("empty")
        return bytes(b ^ 0x5A for b in data[::-1])


@pytest.fixture
def store(tmp_path):
    return FileSecretStore(tmp_path / "secrets", XorProtector())


def files(root):
    return sorted(p for p in root.rglob("*") if p.is_file())


# --- store, retrieve, delete -----------------------------------------------------------------------------------------------
def test_a_secret_round_trips_and_is_never_written_in_plaintext(store, tmp_path):
    store.put(REF, SECRET)
    assert store.get(REF) == SECRET and store.status(REF) is SecretStatus.AVAILABLE
    (blob,) = files(tmp_path / "secrets")
    raw = blob.read_bytes()
    import base64
    assert SECRET not in raw and base64.b64encode(SECRET) not in raw  # neither as is nor merely base64-encoded


def test_overwriting_replaces_the_secret_and_leaves_no_temporary_file(store, tmp_path):
    store.put(REF, b"first")
    store.put(REF, b"second")
    assert store.get(REF) == b"second"
    assert [p.suffix for p in files(tmp_path / "secrets")] == [".bin"]


def test_delete_removes_exactly_that_secret_and_is_repeatable(store, tmp_path):
    other = SecretRef("gmail", "box-2")
    store.put(REF, SECRET)
    store.put(other, b"other-secret")
    assert store.delete(REF) is True
    assert store.get(REF) is None and store.status(REF) is SecretStatus.MISSING
    assert store.delete(REF) is False  # nothing left to delete
    assert store.get(other) == b"other-secret"  # a neighbour is untouched
    store.delete(other)
    assert not (tmp_path / "secrets" / "gmail").exists()  # empty folders are tidied, nothing else is


def test_a_missing_secret_is_none_not_an_error(store):
    assert store.get(REF) is None and store.status(REF) is SecretStatus.MISSING


@pytest.mark.parametrize("bad", [b"", "text", None])
def test_only_non_empty_bytes_can_be_stored(store, bad):
    with pytest.raises(ValueError):
        store.put(REF, bad)


# --- namespaces ---------------------------------------------------------------------------------------------------------------
def test_secrets_are_separated_by_provider_mailbox_and_name(store):
    refs = [SecretRef("gmail", "a"), SecretRef("gmail", "b"), SecretRef("outlook", "a"), SecretRef("gmail", "a", "backup")]
    for i, ref in enumerate(refs):
        store.put(ref, f"secret-{i}".encode())
    assert [store.get(r) for r in refs] == [f"secret-{i}".encode() for i in range(4)]
    assert store.get(SecretRef("gmail", "c")) is None and store.get(SecretRef("imap", "a")) is None  # wrong references find nothing
    store.delete(refs[0])
    assert store.get(refs[1]) is not None and store.get(refs[2]) is not None  # deleting one never touches another


@pytest.mark.parametrize("bad", [("Gmail", "a"), ("gmail", "../a"), ("gmail", "a/b"), ("gmail", "a\\b"), ("gmail", ""), ("", "a"),
                                 ("gmail", ".."), ("gmail", "a" * 65), ("gmail", "me@example.org"), ("gmail", "a:b")])
def test_references_that_could_escape_the_store_or_use_an_address_are_rejected(bad):
    with pytest.raises(ValueError):
        SecretRef(*bad)
    with pytest.raises(ValueError):
        SecretRef("gmail", "ok", "../name")


def test_a_blob_copied_onto_another_reference_is_rejected_not_used(store, tmp_path):
    a, b = SecretRef("gmail", "a"), SecretRef("gmail", "b")
    store.put(a, SECRET)
    src = tmp_path / "secrets" / "gmail" / "a" / "credentials.bin"
    dst = tmp_path / "secrets" / "gmail" / "b"
    dst.mkdir(parents=True)
    (dst / "credentials.bin").write_bytes(src.read_bytes())
    assert store.status(b) is SecretStatus.UNREADABLE
    with pytest.raises(SecretUnreadable):
        store.get(b)  # one mailbox's credentials can never be handed out as another's
    assert store.get(a) == SECRET


# --- corrupted and unavailable storage ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("damage", [b"not encrypted at all", b"\x00\x01\x02", b"x" * 500])
def test_corrupted_data_is_unreadable_which_is_different_from_missing(store, tmp_path, damage):
    store.put(REF, SECRET)
    (blob,) = files(tmp_path / "secrets")
    blob.write_bytes(damage)
    assert store.status(REF) is SecretStatus.UNREADABLE
    with pytest.raises(SecretUnreadable) as e:
        store.get(REF)
    assert str(e.value) == "secret_unreadable" and SECRET.decode() not in repr(e.value)


def test_a_truncated_blob_is_unreadable(store, tmp_path):
    store.put(REF, SECRET)
    (blob,) = files(tmp_path / "secrets")
    blob.write_bytes(blob.read_bytes()[:10])
    assert store.status(REF) is SecretStatus.UNREADABLE


def test_an_unusable_platform_reports_unavailable_and_stores_nothing(tmp_path):
    root = tmp_path / "secrets"
    store = FileSecretStore(root, UnavailableProtector())
    assert store.status(REF) is SecretStatus.UNAVAILABLE and store.backend == {"backend": "unavailable", "encrypted": False, "available": False}
    with pytest.raises(SecretStoreUnavailable):
        store.put(REF, SECRET)
    with pytest.raises(SecretStoreUnavailable):
        store.get(REF)
    assert not root.exists()  # nothing was written, not even a folder


def test_there_is_no_plaintext_fallback(tmp_path, monkeypatch):
    with pytest.raises(SecretStoreUnavailable):  # the "file permissions only" protector is refused outright
        FileSecretStore(tmp_path / "s", FilePermissionProtector())
    monkeypatch.setattr(module, "_is_windows", lambda: False)  # any non-Windows platform: no real implementation yet
    protector = default_secret_protector()
    assert isinstance(protector, UnavailableProtector) and not isinstance(protector, FilePermissionProtector)
    assert describe_protector(protector) == {"backend": "unavailable", "encrypted": False, "available": False}
    store = FileSecretStore(tmp_path / "s")
    with pytest.raises(SecretStoreUnavailable):
        store.put(REF, SECRET)
    assert not (tmp_path / "s").exists()


def test_a_failing_encryption_call_is_reported_as_unavailable_and_writes_nothing(tmp_path):
    class Broken(XorProtector):
        def protect(self, data):
            raise TokenProtectionError("DPAPI failed with SECRET-DETAIL")

    store = FileSecretStore(tmp_path / "s", Broken())
    with pytest.raises(SecretStoreUnavailable) as e:
        store.put(REF, SECRET)
    assert "SECRET-DETAIL" not in str(e.value) and not (tmp_path / "s" / "gmail" / "box-1" / "credentials.bin").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
def test_the_real_windows_backend_works_and_does_not_leave_plaintext(tmp_path):
    store = FileSecretStore(tmp_path / "s")  # default protector = DPAPI, the same one the Gmail tokens use
    assert store.backend == {"backend": "windows-dpapi", "encrypted": True, "available": True}
    store.put(REF, SECRET)
    assert store.get(REF) == SECRET
    (blob,) = files(tmp_path / "s")
    assert SECRET not in blob.read_bytes()
    blob.write_bytes(b"garbage")
    assert store.status(REF) is SecretStatus.UNREADABLE


def test_the_default_protector_type_matches_the_platform():
    p = default_secret_protector()
    if os.name == "nt":
        assert p.name == "windows-dpapi" and p.encrypted is True and p.name == default_protector().name
    else:
        assert isinstance(p, UnavailableProtector)


# --- nothing leaks ---------------------------------------------------------------------------------------------------------------
def test_no_secret_in_reprs_errors_or_logs(store, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    store.put(REF, SECRET)
    store.get(REF)
    store.status(REF)
    (blob,) = files(tmp_path / "secrets")
    blob.write_bytes(b"corrupt")
    with pytest.raises(SecretUnreadable) as e:
        store.get(REF)
    store.delete(REF)
    shown = " ".join([repr(REF), repr(store), repr(e.value), str(e.value), caplog.text, repr(store.backend)])
    assert SECRET.decode() not in shown and "SYNTHETIC" not in shown
