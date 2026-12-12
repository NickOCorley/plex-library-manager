"""Send a short run summary somewhere a person will see it.

Each URL in notify.urls picks its channel by its shape:
  https://discord.com/api/webhooks/...      Discord channel webhook
  https://ntfy.sh/my-topic  or  ntfy://host/topic   ntfy push notification (phone/desktop)
  smtp://user:pass@mail.example.com:587/?to=me@example.com[&from=...]   e-mail (smtps:// for SSL)
  anything else (http/https)                 JSON POST {"title": ..., "message": ...}
"""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage
from typing import List, Optional
from urllib.parse import parse_qs, unquote, urlparse

import requests

from . import __version__

log = logging.getLogger(__name__)
UA = {'User-Agent': f'plex-library-manager/{__version__}'}


def kind_of(url: str) -> str:
    u = urlparse(url)
    if u.scheme in ('smtp', 'smtps'):
        return 'email'
    if u.scheme == 'ntfy' or 'ntfy' in u.netloc:
        return 'ntfy'
    if u.netloc.endswith(('discord.com', 'discordapp.com')) and '/api/webhooks/' in u.path:
        return 'discord'
    if u.scheme in ('http', 'https'):
        return 'webhook'
    return 'unknown'


def _redact(url: str) -> str:
    u = urlparse(url)
    if u.password:
        return url.replace(f':{u.password}@', ':***@')
    if kind_of(url) == 'discord':
        return url.split('/api/webhooks/')[0] + '/api/webhooks/***'
    return url


def _discord(url: str, title: str, message: str, s: requests.Session) -> None:
    text = f'**{title}**\n{message}'
    r = s.post(url, json={'content': text[:1990]}, headers=UA, timeout=20)
    r.raise_for_status()


def _ntfy(url: str, title: str, message: str, s: requests.Session, priority: str) -> None:
    if url.startswith('ntfy://'):
        url = 'https://' + url[len('ntfy://'):]
    headers = dict(UA, Title=title.encode('utf-8').decode('latin-1', 'replace'), Tags='clapper',
                   Priority=priority)
    r = s.post(url, data=message.encode('utf-8'), headers=headers, timeout=20)
    r.raise_for_status()


def _webhook(url: str, title: str, message: str, s: requests.Session) -> None:
    r = s.post(url, json={'title': title, 'message': message}, headers=UA, timeout=20)
    r.raise_for_status()


def _email(url: str, title: str, message: str) -> None:
    u = urlparse(url)
    q = parse_qs(u.query)
    to = q.get('to', [''])[0]
    if not to:
        raise ValueError('e-mail URL needs ?to=address')
    sender = q.get('from', [unquote(u.username or '') or f'plexlm@{u.hostname}'])[0]
    msg = EmailMessage()
    msg['Subject'], msg['From'], msg['To'] = title, sender, to
    msg.set_content(message)
    port = u.port or (465 if u.scheme == 'smtps' else 587)
    if u.scheme == 'smtps':
        server = smtplib.SMTP_SSL(u.hostname, port, context=ssl.create_default_context(), timeout=30)
    else:
        server = smtplib.SMTP(u.hostname, port, timeout=30)
        if port != 25:
            server.starttls(context=ssl.create_default_context())
    with server:
        if u.username:
            server.login(unquote(u.username), unquote(u.password or ''))
        server.send_message(msg)


def send(urls: List[str], title: str, message: str, *, problem: bool = False,
         session: Optional[requests.Session] = None) -> List[str]:
    """Deliver to every URL; returns error descriptions (never raises)."""
    s = session or requests.Session()
    errors = []
    for url in urls:
        k = kind_of(url)
        try:
            if k == 'discord':
                _discord(url, title, message, s)
            elif k == 'ntfy':
                _ntfy(url, title, message, s, 'high' if problem else 'default')
            elif k == 'email':
                _email(url, title, message)
            elif k == 'webhook':
                _webhook(url, title, message, s)
            else:
                raise ValueError('not a URL this tool understands')
        except Exception as e:
            errors.append(f'{_redact(url)}: {e}')
    return errors
