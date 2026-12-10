"""IMAP/SMTP transport for the email adapter.

Connects, searches, fetches raw message bytes, optionally marks messages seen
after fetching the batch, and sends replies over SMTP. No parsing — that's
:mod:`.parsing`. Live network flows, exercised by integration/manual testing.
"""

from __future__ import annotations

import imaplib
import smtplib
import ssl
from email.message import EmailMessage

from loguru import logger

from raven.channels.adapters.email import parsing


class EmailMailbox:
    """Thin wrapper over imaplib/smtplib, driven by the dispensed email config view."""

    def __init__(self, config):
        self.config = config

    def search_fetch(self, search_criteria: tuple[str, ...], *, mark_seen: bool, limit: int) -> list[tuple[str, bytes]]:
        """Search the mailbox and return ``(uid, raw_bytes)`` per match, newest
        ``limit`` only when ``limit > 0``. Once the fetch loop completes, attempt
        to mark seen every message whose body was fetched and extracted when
        ``mark_seen`` is set; an IMAP abort (including a read-only refusal) ends
        the remaining attempts. Log marking failures and still return the batch.
        Marking reuses the SEARCH sequence numbers, so it assumes no concurrent
        EXPUNGE renumbers the mailbox between SEARCH and STORE. Dedup/parsing are
        the caller's concern.
        """
        results: list[tuple[str, bytes]] = []
        ids_to_mark: list[bytes] = []
        mailbox = self.config.imap_mailbox or "INBOX"
        client = (
            imaplib.IMAP4_SSL(self.config.imap_host, self.config.imap_port)
            if self.config.imap_use_ssl
            else imaplib.IMAP4(self.config.imap_host, self.config.imap_port)
        )
        try:
            client.login(self.config.imap_username, self.config.imap_password)
            if client.select(mailbox)[0] != "OK":
                return results
            status, data = client.search(None, *search_criteria)
            if status != "OK" or not data:
                return results

            ids = data[0].split()
            if limit > 0 and len(ids) > limit:
                ids = ids[-limit:]
            for imap_id in ids:
                status, fetched = client.fetch(imap_id, "(BODY.PEEK[] UID)")
                if status != "OK" or not fetched:
                    continue
                raw = parsing.extract_message_bytes(fetched)
                if raw is None:
                    continue
                results.append((parsing.extract_uid(fetched), raw))
                if mark_seen:
                    ids_to_mark.append(imap_id)

            for imap_id in ids_to_mark:
                try:
                    status, _ = client.store(imap_id, "+FLAGS", "\\Seen")
                except imaplib.IMAP4.abort as e:
                    logger.warning(
                        "Stopped marking IMAP messages as seen at {}: {}", imap_id.decode(errors="replace"), e
                    )
                    break
                except Exception as e:
                    logger.warning("Failed to mark IMAP message {} as seen: {}", imap_id.decode(errors="replace"), e)
                    continue
                if status != "OK":
                    logger.warning(
                        "Failed to mark IMAP message {} as seen: STORE returned {}",
                        imap_id.decode(errors="replace"),
                        status,
                    )
        finally:
            try:
                client.logout()
            except Exception:
                pass
        return results

    def smtp_send(self, msg: EmailMessage) -> None:
        if self.config.smtp_use_ssl:
            with smtplib.SMTP_SSL(self.config.smtp_host, self.config.smtp_port, timeout=30) as smtp:
                smtp.login(self.config.smtp_username, self.config.smtp_password)
                smtp.send_message(msg)
            return
        with smtplib.SMTP(self.config.smtp_host, self.config.smtp_port, timeout=30) as smtp:
            if self.config.smtp_use_tls:
                smtp.starttls(context=ssl.create_default_context())
            smtp.login(self.config.smtp_username, self.config.smtp_password)
            smtp.send_message(msg)
