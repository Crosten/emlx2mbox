#!/usr/bin/env python3
"""
emlx2mbox — Convert Apple Mail .emlx files into standard .mbox archives,
correctly handling external attachments and partial downloads.

Why this exists
---------------
Apple Mail (macOS) stores each email as an .emlx file under ~/Library/Mail.
Two quirks make naive conversion lose data:

  1) Many attachments are stored OUTSIDE the .emlx file, in a sibling
     `Attachments/<msgid>/` directory. The .emlx only has a MIME stub.

  2) Emails downloaded only as headers/text are named `<msgid>.partial.emlx`
     (note the double extension). External attachments use the bare msgid,
     so naive code that strips one extension misses them entirely.

Apple Mail's built-in "Export Mailbox" feature is known to drop attachments
because of (1). This script handles both cases and produces a self-contained
.mbox file where each attachment is properly base64-embedded in the message
MIME, exactly like a normal email.

Usage
-----
Convert a single mbox folder (e.g. an Inbox.mbox) to a standard .mbox file:

  python emlx2mbox.py SOURCE OUTPUT

  SOURCE   Path to an Apple Mail .mbox folder (the folder, not a file).
           Example: ~/Library/Mail/V10/<uuid>/INBOX.mbox
  OUTPUT   Path to the output .mbox file.
           Example: ~/Archive/Inbox.mbox

Options:
  --split-by-sender EMAIL    For Gmail "All Mail" folders that mix sent and
                              received: filter messages by From: address.
                              Combine with --keep below.
  --keep {sent,received}     Used with --split-by-sender. Keep only messages
                              where the From: address either matches (sent)
                              or does NOT match (received) the given address.
  --extract-attachments DIR  Also extract attachments to DIR/<date>_<subject>/
                              for easy Finder browsing.
  --index-csv PATH           Write a CSV index of all exported emails to PATH.
  --label LABEL              Label written into the CSV's mailbox column.

Examples
--------
  # Plain conversion of an Inbox
  python emlx2mbox.py ~/Library/Mail/V10/UUID/INBOX.mbox ~/Archive/Inbox.mbox

  # Split a Gmail All Mail folder into received-only
  python emlx2mbox.py \\
      ~/Library/Mail/V10/UUID/[Gmail].mbox/Tutti\\ i\\ messaggi.mbox \\
      ~/Archive/Inbox.mbox \\
      --split-by-sender me@example.com --keep received

  # With attachment extraction and CSV index
  python emlx2mbox.py SRC OUT \\
      --extract-attachments ~/Archive/attachments \\
      --index-csv ~/Archive/index.csv

License: MIT
"""

from __future__ import annotations

import argparse
import base64
import csv
import email
import email.generator
import email.header
import email.message
import email.policy
import io
import mimetypes
import re
import sys
from datetime import datetime
from email.utils import parsedate_to_datetime, parseaddr
from pathlib import Path


# ─── emlx parsing ────────────────────────────────────────────────────────────

def read_emlx(path: Path) -> bytes | None:
    """
    Read an .emlx file and return the pure RFC 822 message bytes.

    The .emlx format is: <byte_count>\\n<RFC822_message><Apple_plist_metadata>
    We strip the byte-count header and trailing plist.
    """
    try:
        raw = path.read_bytes()
    except OSError:
        return None

    nl = raw.find(b'\n')
    if nl == -1:
        return None
    try:
        msg_len = int(raw[:nl].strip())
    except ValueError:
        return None

    return raw[nl + 1 : nl + 1 + msg_len]


def emlx_msg_id(emlx_path: Path) -> str:
    """
    Extract the message ID from an emlx filename, correctly handling both
    `12345.emlx` and `12345.partial.emlx`. Path.stem doesn't work because
    it only strips the last extension.
    """
    name = emlx_path.name
    if name.endswith('.partial.emlx'):
        return name[: -len('.partial.emlx')]
    if name.endswith('.emlx'):
        return name[: -len('.emlx')]
    return emlx_path.stem


def find_external_attachments(emlx_path: Path) -> dict[str, Path]:
    """
    Locate externally-stored attachments for this emlx file.

    Apple Mail layout:
      .../Data/X/Y/Z/Messages/12345.emlx
      .../Data/X/Y/Z/Attachments/12345/<part_index>/<filename>
    """
    msg_id = emlx_msg_id(emlx_path)
    data_dir = emlx_path.parent.parent   # Messages's parent
    att_dir = data_dir / "Attachments" / msg_id

    result: dict[str, Path] = {}
    if att_dir.exists():
        for f in att_dir.rglob("*"):
            if f.is_file():
                result[f.name] = f
    return result


def _decode_filename(fn: str) -> str:
    """Decode MIME-encoded filenames (e.g. RFC 2047 =?utf-8?b?...?=)."""
    if not fn:
        return ""
    try:
        parts = email.header.decode_header(fn)
        return ''.join(
            p.decode(enc or 'utf-8', errors='replace') if isinstance(p, bytes) else p
            for p, enc in parts
        )
    except Exception:
        return fn


def merge_external_attachments(msg_bytes: bytes, ext_atts: dict[str, Path]) -> bytes:
    """
    Walk the message MIME tree, find attachment parts with empty payloads,
    and substitute matching files from the external Attachments/ directory.
    """
    if not ext_atts:
        return msg_bytes

    try:
        msg = email.message_from_bytes(msg_bytes, policy=email.policy.compat32)
    except Exception:
        return msg_bytes

    modified = False

    for part in msg.walk():
        if part.get_content_maintype() == 'multipart':
            continue
        fn_raw = part.get_filename()
        if not fn_raw:
            continue
        fn = _decode_filename(fn_raw)

        # If payload already has data, leave it alone
        payload = part.get_payload(decode=True)
        if payload and len(payload) > 0:
            continue

        # Look for matching file (exact, then loose match)
        match = ext_atts.get(fn)
        if not match:
            for name, fpath in ext_atts.items():
                if name == fn or fpath.name == fn:
                    match = fpath
                    break
        if not match:
            clean = re.sub(r'[^\w.]', '', fn).lower()
            for name, fpath in ext_atts.items():
                if re.sub(r'[^\w.]', '', name).lower() == clean:
                    match = fpath
                    break

        if match:
            try:
                data = match.read_bytes()
                part.set_payload(base64.encodebytes(data).decode('ascii'))
                part['Content-Transfer-Encoding'] = 'base64'
                if not part.get_content_type():
                    guess, _ = mimetypes.guess_type(str(match))
                    if guess:
                        part.set_type(guess)
                modified = True
            except Exception:
                pass

    if modified:
        buf = io.BytesIO()
        email.generator.BytesGenerator(buf, mangle_from_=False).flatten(msg)
        return buf.getvalue()

    return msg_bytes


# ─── mbox output ─────────────────────────────────────────────────────────────

def to_mbox_entry(msg_bytes: bytes) -> bytes:
    """
    Wrap a message in a standard mbox From_ line. Escapes any "From " at the
    start of a line inside the body by prefixing with `>` per the mbox spec.
    """
    try:
        msg = email.message_from_bytes(msg_bytes, policy=email.policy.compat32)
        date_str = msg.get('Date', '')
        try:
            dt = parsedate_to_datetime(date_str)
            mbox_date = dt.strftime('%a %b %d %H:%M:%S %Y')
        except Exception:
            mbox_date = datetime.now().strftime('%a %b %d %H:%M:%S %Y')
        _, sender = parseaddr(msg.get('From', ''))
        if not sender:
            sender = 'unknown@unknown'
    except Exception:
        sender = 'unknown@unknown'
        mbox_date = datetime.now().strftime('%a %b %d %H:%M:%S %Y')

    from_line = f"From {sender} {mbox_date}\n".encode('utf-8', errors='replace')
    escaped = re.sub(rb'^(>*From )', rb'>\1', msg_bytes, flags=re.MULTILINE)
    return from_line + escaped + b'\n'


def extract_meta(msg_bytes: bytes) -> dict:
    """Pull date/from/to/subject/attachments for index.csv."""
    try:
        msg = email.message_from_bytes(msg_bytes, policy=email.policy.compat32)
        date_raw = msg.get('Date', '')
        try:
            dt = parsedate_to_datetime(date_raw)
            date_str = dt.strftime('%Y-%m-%d %H:%M:%S')
        except Exception:
            date_str = date_raw
        atts = []
        for part in msg.walk():
            if part.get_content_maintype() == 'multipart':
                continue
            fn = part.get_filename()
            if fn:
                atts.append(_decode_filename(fn))
        return {
            'date':        date_str,
            'from':        msg.get('From', ''),
            'to':          msg.get('To', ''),
            'subject':     msg.get('Subject', ''),
            'attachments': '; '.join(atts),
        }
    except Exception:
        return {'date': '', 'from': '', 'to': '', 'subject': '', 'attachments': ''}


def extract_attachments_to_folder(msg_bytes: bytes, out_dir: Path) -> int:
    """Save attachments to out_dir/<YYYY-MM-DD_subject>/. Returns count saved."""
    saved = 0
    try:
        msg = email.message_from_bytes(msg_bytes, policy=email.policy.compat32)
        date_raw = msg.get('Date', '')
        try:
            dt = parsedate_to_datetime(date_raw)
            date_prefix = dt.strftime('%Y-%m-%d')
        except Exception:
            date_prefix = 'unknown-date'
        subject = _decode_filename(msg.get('Subject', 'no-subject'))
        safe_subject = re.sub(r'[^\w\- ]', '_', subject)[:60].strip() or 'no-subject'
        folder = out_dir / f"{date_prefix}_{safe_subject}"

        for part in msg.walk():
            if part.get_content_maintype() == 'multipart':
                continue
            fn_raw = part.get_filename()
            if not fn_raw:
                continue
            fn = _decode_filename(fn_raw)
            data = part.get_payload(decode=True)
            if not data:
                continue
            folder.mkdir(parents=True, exist_ok=True)
            out_path = folder / fn
            i = 1
            while out_path.exists():
                out_path = folder / f"{out_path.stem}_{i}{out_path.suffix}"
                i += 1
            out_path.write_bytes(data)
            saved += 1
    except Exception:
        pass
    return saved


# ─── conversion driver ───────────────────────────────────────────────────────

def convert(
    source: Path,
    out_mbox: Path,
    split_by_sender: str | None = None,
    keep: str | None = None,
    extract_attachments: Path | None = None,
    index_csv: Path | None = None,
    label: str = "",
) -> dict:
    """
    Convert all .emlx files under `source` (recursively) into a single .mbox.

    Returns a stats dict.
    """
    if not source.exists():
        raise FileNotFoundError(f"Source does not exist: {source}")

    out_mbox.parent.mkdir(parents=True, exist_ok=True)
    if extract_attachments:
        extract_attachments.mkdir(parents=True, exist_ok=True)

    stats = {
        'total':            0,
        'written':          0,
        'skipped_filter':   0,
        'unreadable':       0,
        'missing_payload':  0,
        'warnings':         [],
    }

    index_rows: list[dict] = []
    sender_lc = split_by_sender.lower() if split_by_sender else None

    emlx_files = sorted(source.rglob("*.emlx"))
    print(f"  Found {len(emlx_files)} .emlx file(s) under {source}")

    with open(out_mbox, 'wb') as out:
        for emlx in emlx_files:
            stats['total'] += 1
            msg_bytes = read_emlx(emlx)
            if not msg_bytes:
                stats['unreadable'] += 1
                stats['warnings'].append(f"[unreadable] {emlx}")
                continue

            # Sender filter (for Gmail All Mail)
            if sender_lc and keep:
                try:
                    msg = email.message_from_bytes(msg_bytes, policy=email.policy.compat32)
                    _, from_addr = parseaddr(msg.get('From', ''))
                    is_sent = sender_lc in (from_addr or '').lower()
                    if keep == 'sent' and not is_sent:
                        stats['skipped_filter'] += 1; continue
                    if keep == 'received' and is_sent:
                        stats['skipped_filter'] += 1; continue
                except Exception:
                    pass

            # Merge external attachments
            ext_atts = find_external_attachments(emlx)
            if ext_atts:
                msg_bytes = merge_external_attachments(msg_bytes, ext_atts)

            # Detect remaining empty-payload attachments (truly missing)
            try:
                check = email.message_from_bytes(msg_bytes, policy=email.policy.compat32)
                for part in check.walk():
                    if part.get_content_maintype() == 'multipart':
                        continue
                    fn = part.get_filename()
                    if fn and not part.get_payload(decode=True):
                        stats['missing_payload'] += 1
                        stats['warnings'].append(
                            f"[missing attachment] {emlx.name} -> {_decode_filename(fn)}"
                        )
            except Exception:
                pass

            # Write to mbox
            out.write(to_mbox_entry(msg_bytes))
            stats['written'] += 1

            # Optional: extract attachments to flat folder
            if extract_attachments:
                extract_attachments_to_folder(msg_bytes, extract_attachments)

            # Index row
            if index_csv is not None:
                row = extract_meta(msg_bytes)
                row['mailbox'] = label or out_mbox.stem
                row['source_file'] = emlx.name
                index_rows.append(row)

    # Write index.csv
    if index_csv is not None and index_rows:
        index_csv.parent.mkdir(parents=True, exist_ok=True)
        fieldnames = ['date', 'from', 'to', 'subject', 'attachments', 'mailbox', 'source_file']
        # Append if exists, else create with header
        new_file = not index_csv.exists()
        with open(index_csv, 'a', newline='', encoding='utf-8') as f:
            w = csv.DictWriter(f, fieldnames=fieldnames)
            if new_file:
                w.writeheader()
            index_rows.sort(key=lambda r: r.get('date', ''))
            w.writerows(index_rows)

    return stats


# ─── CLI ─────────────────────────────────────────────────────────────────────

def main(argv=None):
    p = argparse.ArgumentParser(
        prog='emlx2mbox',
        description='Convert Apple Mail .emlx files to standard .mbox, '
                    'correctly handling external attachments and partial downloads.',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='See file docstring for examples.',
    )
    p.add_argument('source', type=Path,
                   help='Source .mbox folder (Apple Mail format)')
    p.add_argument('output', type=Path,
                   help='Output .mbox file')
    p.add_argument('--split-by-sender', metavar='EMAIL',
                   help='Filter by From: address (for Gmail All Mail folders)')
    p.add_argument('--keep', choices=['sent', 'received'],
                   help='With --split-by-sender: keep only sent or received')
    p.add_argument('--extract-attachments', type=Path, metavar='DIR',
                   help='Also extract attachments to DIR/<date>_<subject>/')
    p.add_argument('--index-csv', type=Path, metavar='PATH',
                   help='Append an index row per email to this CSV file')
    p.add_argument('--label', default='',
                   help='Label for the mailbox column in --index-csv')

    args = p.parse_args(argv)

    if args.split_by_sender and not args.keep:
        p.error('--split-by-sender requires --keep {sent,received}')
    if args.keep and not args.split_by_sender:
        p.error('--keep requires --split-by-sender EMAIL')

    print(f"emlx2mbox")
    print(f"  source: {args.source}")
    print(f"  output: {args.output}")
    if args.split_by_sender:
        print(f"  filter: {args.keep} (sender match: {args.split_by_sender})")

    stats = convert(
        source=args.source,
        out_mbox=args.output,
        split_by_sender=args.split_by_sender,
        keep=args.keep,
        extract_attachments=args.extract_attachments,
        index_csv=args.index_csv,
        label=args.label,
    )

    print()
    print(f"  Total .emlx scanned:        {stats['total']}")
    print(f"  Written to mbox:            {stats['written']}")
    if stats['skipped_filter']:
        print(f"  Skipped by sender filter:   {stats['skipped_filter']}")
    if stats['unreadable']:
        print(f"  Unreadable files:           {stats['unreadable']}")
    if stats['missing_payload']:
        print(f"  Attachments not on disk:    {stats['missing_payload']}  "
              f"(see warnings)")
    if stats['warnings'][:5]:
        print(f"\n  First few warnings:")
        for w in stats['warnings'][:5]:
            print(f"    {w}")
        if len(stats['warnings']) > 5:
            print(f"    ... and {len(stats['warnings'])-5} more")

    return 0


if __name__ == '__main__':
    sys.exit(main())
