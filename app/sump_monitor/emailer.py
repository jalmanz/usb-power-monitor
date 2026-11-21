"""Gmail SMTP sender with a persistent retry queue.

Alerts are appended to email_queue.json and delivered in order by a background thread.
If delivery fails (internet down, bad credentials, ...), the item stays queued and is retried
with backoff (30 s doubling to 5 min) until it succeeds — across app restarts too.
"""
from __future__ import annotations

import json
import os
import smtplib
import ssl
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Callable

import certifi

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 587
BACKOFF_START_S = 30
BACKOFF_MAX_S = 300


@dataclass
class SmtpSettings:
    sender: str
    password: str
    recipients: list[str]

    def problem(self) -> str | None:
        if not self.sender:
            return "Gmail sender address is not set (Settings)"
        if not self.password:
            return "Gmail app password is not set (Settings)"
        if not self.recipients:
            return "recipient email address is not set (Settings)"
        return None


def smtp_send(settings: SmtpSettings, subject: str, body: str, timeout: float = 30) -> None:
    msg = EmailMessage()
    msg["From"] = settings.sender
    msg["To"] = ", ".join(settings.recipients)
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="sumpmonitor.local")
    msg.set_content(body)
    ctx = ssl.create_default_context(cafile=certifi.where())
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=timeout) as s:
        s.ehlo()
        s.starttls(context=ctx)
        s.ehlo()
        s.login(settings.sender, settings.password.replace(" ", ""))  # Gmail shows app passwords with spaces
        s.send_message(msg)


def describe_error(e: Exception) -> str:
    if isinstance(e, smtplib.SMTPAuthenticationError):
        return "Gmail rejected the login — check the sender address and app password"
    if isinstance(e, (OSError, smtplib.SMTPServerDisconnected)):
        return f"cannot reach {SMTP_HOST} ({e.__class__.__name__}: {e}) — internet may be down"
    return f"{e.__class__.__name__}: {e}"


class EmailQueue:
    def __init__(self, path: Path,
                 get_settings: Callable[[], SmtpSettings],
                 on_result: Callable[[bool, str], None],
                 send_fn: Callable[[SmtpSettings, str, str], None] = smtp_send,
                 backoff_start: float = BACKOFF_START_S, backoff_max: float = BACKOFF_MAX_S):
        self.path = path
        self._get_settings = get_settings
        self._on_result = on_result
        self._send = send_fn
        self._backoff_start, self._backoff_max = backoff_start, backoff_max
        self._cond = threading.Condition()
        self._items: list[dict] = self._load()
        self._stop = False
        self._wake = False
        self._thread = threading.Thread(target=self._run, name="email-queue", daemon=True)

    # ------------------------------------------------------------ public

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float = 2) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        if self._thread.is_alive():
            self._thread.join(timeout)

    def enqueue(self, subject: str, body: str) -> None:
        with self._cond:
            self._items.append({"id": uuid.uuid4().hex, "subject": subject, "body": body,
                                "created": datetime.now().isoformat(timespec="seconds"),
                                "attempts": 0})
            self._save()
            self._cond.notify_all()

    def retry_now(self) -> None:
        """Settings changed or user asked: skip the current backoff wait."""
        with self._cond:
            self._wake = True
            self._cond.notify_all()

    def pending(self) -> int:
        with self._cond:
            return len(self._items)

    # ------------------------------------------------------------ persistence

    def _load(self) -> list[dict]:
        try:
            items = json.loads(self.path.read_text("utf-8"))
            return [i for i in items if isinstance(i, dict) and "subject" in i and "body" in i]
        except (OSError, ValueError):
            return []

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._items, indent=1), "utf-8")
        os.replace(tmp, self.path)

    # ------------------------------------------------------------ worker

    def _run(self) -> None:
        backoff = self._backoff_start
        while True:
            with self._cond:
                while not self._items and not self._stop:
                    self._cond.wait()
                if self._stop:
                    return
                item = dict(self._items[0])

            body = item["body"]
            try:
                age = (datetime.now() - datetime.fromisoformat(item["created"])).total_seconds()
            except (KeyError, ValueError):
                age = 0
            if age > 120:
                body = (f"(This alert was generated at {item['created'].replace('T', ' ')} and delayed "
                        f"because email could not be sent at the time.)\n\n{body}")

            settings = self._get_settings()
            err = settings.problem()
            if err is None:
                try:
                    self._send(settings, item["subject"], body)
                except Exception as e:  # noqa: BLE001 — any failure means retry later
                    err = describe_error(e)

            with self._cond:
                if err is None:
                    self._items = [i for i in self._items if i.get("id") != item.get("id")]
                    self._save()
                    backoff = self._backoff_start
                else:
                    attempts = item.get("attempts", 0) + 1
                    for i in self._items:
                        if i.get("id") == item.get("id"):
                            i["attempts"] = i.get("attempts", 0) + 1
                            attempts = i["attempts"]
                    self._save()

            if err is None:
                self._on_result(True, f"Email sent to {', '.join(settings.recipients)}: {item['subject']}")
                continue

            # Log the first few failures, then about hourly, so a long internet outage doesn't flood the log.
            if attempts <= 3 or attempts % 12 == 0:
                self._on_result(False, f"Email failed (attempt {attempts}, will keep retrying): "
                                       f"{item['subject']} — {err}")
            with self._cond:
                if not self._wake and not self._stop:
                    self._cond.wait(backoff)
                woke, self._wake = self._wake, False
                if self._stop:
                    return
            backoff = self._backoff_start if woke else min(backoff * 2, self._backoff_max)
