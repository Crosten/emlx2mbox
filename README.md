# emlx2mbox

Convert Apple Mail's `.emlx` files into standard `.mbox` archives — **without losing attachments**.

If you've ever tried to archive your macOS Mail data only to discover that the attachments disappeared, this tool is for you.

## Why this exists

macOS Mail stores each email as an `.emlx` file under `~/Library/Mail/V10/<account-uuid>/<folder>.mbox/...`. Two quirks make naive conversion lose data:

1. **External attachments.** Many attachments aren't stored inside the `.emlx` file at all. They live in a sibling `Attachments/<msgid>/<part>/<filename>` directory, and the `.emlx` only contains a MIME stub. Apple Mail's own "Export Mailbox" feature drops these attachments — this is a long-standing bug.

2. **Partial downloads.** When Mail.app only syncs the headers and text body of an IMAP/Exchange email (the default behavior for older messages), the file is named `<msgid>.partial.emlx`. The corresponding `Attachments/` directory still uses the bare `msgid`, so any tool that strips a single extension (`Path.stem` in Python, `basename` in shell) will fail to find the attachments.

This tool handles both cases and produces a self-contained `.mbox` file where every available attachment is properly base64-embedded in the message MIME, exactly like a normal email.

## Requirements

- Python 3.10+
- macOS, Linux, or Windows (the script only reads files; no Mail.app required)
- Read access to your `~/Library/Mail` directory (on macOS this requires Full Disk Access for your terminal — or copy the data elsewhere first)

No external dependencies. Pure Python standard library.

## Usage

### Basic: convert one mailbox folder

```bash
python emlx2mbox.py \
    ~/Library/Mail/V10/<uuid>/INBOX.mbox \
    ~/Archive/Inbox.mbox
```

The source is a folder (an Apple Mail `.mbox` directory — note that despite the extension, it's a folder, not a file). The output is a single standard `.mbox` file.

### Split a Gmail "All Mail" folder into Inbox and Sent

Gmail's IMAP exposes all messages in a single folder. To split by direction:

```bash
# Received only
python emlx2mbox.py \
    "~/Library/Mail/V10/<uuid>/[Gmail].mbox/All Mail.mbox" \
    ~/Archive/Inbox.mbox \
    --split-by-sender me@example.com --keep received

# Sent only
python emlx2mbox.py \
    "~/Library/Mail/V10/<uuid>/[Gmail].mbox/All Mail.mbox" \
    ~/Archive/Sent.mbox \
    --split-by-sender me@example.com --keep sent
```

### Also extract attachments to a browsable folder

```bash
python emlx2mbox.py SRC OUT \
    --extract-attachments ~/Archive/attachments
```

Attachments are saved to `~/Archive/attachments/<YYYY-MM-DD>_<subject>/<filename>`, so you can browse them in Finder without a mail client.

### Generate a CSV index across multiple runs

```bash
python emlx2mbox.py SRC1 OUT1.mbox --index-csv ~/Archive/index.csv --label "Inbox"
python emlx2mbox.py SRC2 OUT2.mbox --index-csv ~/Archive/index.csv --label "Sent"
```

The CSV is appended to across runs. Columns: `date, from, to, subject, attachments, mailbox, source_file`.

## Browsing the output

Standard `.mbox` files are supported by most email clients:

- **Thunderbird** (recommended for archival viewing — free, offline, native):
  1. Quit Thunderbird completely (Cmd+Q on macOS).
  2. Locate your profile's local folders:
     ```
     ~/Library/Thunderbird/Profiles/<id>.default-release/Mail/Local Folders/
     ```
     (on Linux: `~/.thunderbird/...`; on Windows: `%APPDATA%/Thunderbird/...`)
  3. Copy your `.mbox` files there, **renaming them to remove the `.mbox` extension** (Thunderbird's storage format uses the filename without an extension). To present them as a folder group, place them inside a `MyArchive.sbd/` subdirectory and create an empty file named `MyArchive` alongside it.
  4. Relaunch Thunderbird. The folders appear under "Local Folders" and rebuild their index on first access.

- **macOS Mail**: File → Import Mailboxes → mbox files in a folder → select your output directory.

- **mutt**, **alpine**, **claws-mail**, etc.: open the `.mbox` directly.

## What it cannot recover

If an attachment was never downloaded to your local disk (e.g. you never opened the email and Mail.app's lazy IMAP sync didn't fetch it), the data is genuinely not there. After running, the script reports a count of "attachments not on disk" — these are MIME stubs whose actual file content doesn't exist anywhere in the source. Once your email account is deactivated, that data is unrecoverable.

In practice, attachments most likely to be missing are:
- Emails from years you haven't browsed recently
- Inline HTML images (logos, signature graphics) that you never clicked
- Attachments in sent folders (your own outgoing attachments are rarely re-opened)

## How it works (one paragraph)

For each `.emlx` file: strip the leading byte-count header and trailing Apple plist metadata to get the raw RFC 822 message. Walk the MIME tree; for any attachment part with an empty payload, look in the sibling `Attachments/<msgid>/` directory (correctly stripping `.emlx` *and* `.partial.emlx`), match by filename, and re-inject the bytes as base64. Wrap with an mbox `From_` separator line, escaping any literal `From ` at the start of body lines per the mbox spec. Append to the output file.

## License

MIT — see [LICENSE](LICENSE).

## Contributing

PRs welcome. If you find an Apple Mail layout the script doesn't handle (e.g. older `V8`/`V9` storage formats), please open an issue with a redacted directory listing.
