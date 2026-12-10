"""Offline .eml reader. Builds fictional .eml files in a temp folder; no real email."""

from __future__ import annotations

from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path

import pytest

from invoice_tracking.connectors.email.eml_reader import EmlFolderReader, read_eml


def _write_eml(folder: Path, name: str, *, date: str, attachments: tuple[str, ...] = ()) -> Path:
    msg = EmailMessage()
    msg["From"] = "manager@example.test"
    msg["To"] = '"Pat Example" <parent.example@family.example.test>, other@example.test'
    msg["Cc"] = "copy@example.test"
    msg["Subject"] = "Invoice for October"
    msg["Date"] = date
    msg["Message-ID"] = f"<{name}@example.test>"
    msg.set_content("Hi Pat, please find the invoice attached. SECRET-BODY-TEXT")
    for filename in attachments:
        msg.add_attachment(b"%PDF fake", maintype="application", subtype="pdf", filename=filename)
    path = folder / name / f"{name}.eml"
    path.parent.mkdir(parents=True)
    path.write_bytes(bytes(msg))
    return path


def test_read_eml_keeps_headers_and_filenames_only(tmp_path: Path) -> None:
    path = _write_eml(
        tmp_path,
        "a",
        date="Mon, 02 Nov 2026 09:30:00 -0800",
        attachments=("Invoice to Alex_October 2026.pdf", "Invoice to Jamie_October 2026.pdf"),
    )
    email = read_eml(path)
    assert email.message_id == "<a@example.test>"
    assert email.sent_at == datetime(2026, 11, 2, 17, 30, tzinfo=UTC)
    assert email.to == ("parent.example@family.example.test", "other@example.test")
    assert email.subject == "Invoice for October"
    assert email.attachment_names == (
        "Invoice to Alex_October 2026.pdf",
        "Invoice to Jamie_October 2026.pdf",
    )
    assert "SECRET-BODY-TEXT" not in email.model_dump_json()  # body never kept
    assert "copy@example.test" not in email.model_dump_json()  # Cc never read


def test_folder_reader_filters_by_date_and_sorts_oldest_first(tmp_path: Path) -> None:
    _write_eml(tmp_path, "late", date="Tue, 03 Nov 2026 08:00:00 +0000")
    _write_eml(tmp_path, "early", date="Mon, 02 Nov 2026 08:00:00 +0000")
    _write_eml(tmp_path, "old", date="Thu, 01 Oct 2026 08:00:00 +0000")
    reader = EmlFolderReader(tmp_path)
    emails = list(reader.list_sent_messages(datetime(2026, 11, 1, tzinfo=UTC)))
    assert [e.message_id for e in emails] == ["<early@example.test>", "<late@example.test>"]


def test_folder_reader_rejects_naive_since(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="timezone"):
        list(EmlFolderReader(tmp_path).list_sent_messages(datetime(2026, 11, 1)))


def test_folder_reader_fetches_by_id(tmp_path: Path) -> None:
    _write_eml(tmp_path, "a", date="Mon, 02 Nov 2026 08:00:00 +0000")
    _write_eml(tmp_path, "b", date="Thu, 01 Oct 2026 08:00:00 +0000")
    found = EmlFolderReader(tmp_path).get_messages(["<b@example.test>", "<missing@x>"])
    assert [e.message_id for e in found] == ["<b@example.test>"]


def _write_payment_eml(folder: Path, name: str, *, date: str) -> Path:
    msg = EmailMessage()
    msg["From"] = '"PAT Q EXAMPLE" <notify@payments.example.test>'
    msg["Reply-To"] = "pat.example@family.example.test"
    msg["To"] = "manager@example.test"
    msg["Subject"] = "Interac e-Transfer: PAT Q EXAMPLE sent you $150.00"
    msg["Date"] = date
    msg["Message-ID"] = f"<{name}@example.test>"
    msg["X-PaymentKey"] = f"KEY-{name}"
    msg["X-MessageType"] = "602"
    msg.set_content("SECRET-BODY-TEXT")
    path = folder / f"{name}.eml"
    path.write_bytes(bytes(msg))
    return path


def test_read_eml_keeps_payment_headers_only_when_asked(tmp_path: Path) -> None:
    path = _write_payment_eml(tmp_path, "pay", date="Fri, 06 Nov 2026 09:00:00 +0000")
    plain = read_eml(path)
    assert plain.sender_name == ""
    assert plain.payment_key is None
    assert plain.reply_to == ()
    email = read_eml(path, payment=True)
    assert email.sender_name == "PAT Q EXAMPLE"
    assert email.sender_address == "notify@payments.example.test"
    assert email.reply_to == ("pat.example@family.example.test",)
    assert email.payment_key == "KEY-pay"
    assert email.message_type == "602"
    assert "SECRET-BODY-TEXT" not in email.model_dump_json()


def test_folder_reader_lists_payment_emails_from_since(tmp_path: Path) -> None:
    _write_payment_eml(tmp_path, "new", date="Fri, 06 Nov 2026 09:00:00 +0000")
    _write_payment_eml(tmp_path, "old", date="Thu, 01 Oct 2026 09:00:00 +0000")
    emails = list(
        EmlFolderReader(tmp_path).list_payment_emails(datetime(2026, 11, 1, tzinfo=UTC), "x")
    )
    assert [e.payment_key for e in emails] == ["KEY-new"]
