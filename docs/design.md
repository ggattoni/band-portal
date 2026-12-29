# Design

Band Portal is a self-hosted web portal for one band. Members propose songs, vote on them, and find the recordings, stems and sheet music they need to learn them. Terms are defined in the [glossary](https://github.com/ggattoni/band-portal/blob/main/GLOSSARY.md).

## Principles

- **Phone first.** Screens are designed for a phone and scale up to a desktop.
- **Browser only.** There is no app to install and no offline mode.
- **Self-hosted.** Fonts and scripts are bundled. Outside services are optional, and the portal keeps working without them.
- **Uploads are precious.** Files are kept exactly as uploaded, and nothing is deleted as a side effect of something else.

## Release 1

### Look

- Dark slate with one accent color, set in Instrument Sans.
- Home and the Song page put the Member's own parts first.
- The Songs screen has a row of Stage buttons above a grid of covers, so every Stage is one tap away.

### Accounts

- On first start, the container log shows a one-time setup link that creates the first Admin.
- Admins invite Members with a one-time link, and can note who it is for. The Member picks a username and password. Password resets use the same kind of link, so no email server is needed.
- Each Member can set several Instruments and chooses English or Italian. The first choice follows the browser.

### Login security

The login page may be reachable from the public internet, so login is designed for that.

- **Passkeys:** Members can add passkeys, including ones kept in a password manager, and then sign in without a password. Each can have an optional name, seen only by its owner. The portal doesn't guess one from the device, because a password manager can share a passkey between devices. An Admin must add a passkey before using Admin features. There are no authenticator-app codes.
- **Admins and passwords:** once an Admin has a passkey, their password alone no longer signs them in. An Admin who loses every passkey starts again with a command on the server.
- **Passwords:** at least 12 characters, checked against a bundled list of common passwords, and stored with Argon2id.
- **Links:** setup and reset links last 24 hours, invites 7 days, and each works once. There is no public sign-up. Creating a reset link locks the account at once: its password, passkeys and sessions stop working until the link is used. Admins can only be reset on the server.
- **Recent sign-in:** changing a password, passkeys or Members needs a sign-in from the last 15 minutes. Pages ask for it before showing those forms. If a form still arrives too late, nothing is changed or kept, and the portal says so.
- **Leaving the band:** Admins block a Member, which signs them out at once and can be undone.
- **Guessing:** repeated failures slow down further attempts, per account and per address. Messages never reveal whether a username exists.
- **Sessions:** last 30 days, kept on the server and revocable, in `HttpOnly`, `Secure`, `SameSite` cookies. A password reset signs the Member out everywhere. Every change is protected against requests forged by other sites.
- **Files:** every upload and download needs a login, and uploaded files are never served in a way that lets them run as web pages.
- **Address:** passkeys need HTTPS and belong to one hostname. The host sets the portal's public address, and changing it means registering passkeys again.

### Songs

- Only the title is required. A Song with the same title, ignoring case, accents and punctuation, shows a warning that can be passed, both when adding a Song and when renaming one. Any Member can correct the title and artist.
- Members add Songs as Proposals. Proposing counts as a yes, which can be changed. Admins can add a Song in any Stage.
- Any Member can move a Song to any Stage. Every move is recorded with who made it and when. Moving a Song keeps its Votes, so moving it by mistake loses nothing.
- Members vote yes, maybe or no on Proposals and can change their Vote. Votes never move a Song. Blocked Members' Votes don't count.
- Each Song has a Shared Note, and a Personal Note per Member. Notes keep their spaces and line breaks and use an equal-width font, so chords stay above their words unless a line is too long for the screen and wraps. If someone else saved the Shared Note, or the title and artist, first, the portal shows both versions instead of overwriting one.
- Songs can't be deleted. Mistakes go to Archived.
- Until Songs have pictures, each gets a cover drawn from its number.
- The home screen starts with the Songs the Band is rehearsing, which become the Member's own parts to learn once there is material, followed by Proposals that need their Vote and recently added material. The Songs tab shows how many Votes are waiting.

### Material

- **Reference Track:** uploaded, or downloaded from a YouTube link. The link is saved at once and the download runs in the background. It retries while there is no connection. If the video is unavailable, it stops and shows the reason. An uploaded file always wins over a download. The host can turn downloads off.
- **Stems:** WAV, FLAC, MP3, M4A or OGG, each with an Instrument and an optional label. The portal warns when a Stem's length differs from the others. Stems can be downloaded together as a ZIP.
- **Sheets:** PDF, opened in the browser, or MusicXML, download only.
- **Attachments:** any other file, download only.
- A Song page shows material for the Member's own Instruments first.
- Any Member can add files. Only the uploader or an Admin can replace or delete them. Deleted files stay in a trash for 30 days.
- Files are limited to 200 MB each by default.

### Band identity

- Admins set the Band's name, logo and accent color at first setup and in Settings.
- The accent is adjusted when text on it would be hard to read.
- The name and logo are visible on the public login page.

## Technology

- Python 3.12, FastAPI, Jinja2 and htmx, with Tailwind built by its standalone CLI. No Node toolchain.
- gettext translations.
- Dates use one time zone for the whole Band, set by the host, so everyone sees the same day.
- One container with SQLite. See [ADR 0001](adr/0001-single-container-with-sqlite.md).
- The database is backed up nightly and seven copies are kept. Hosts back up the uploaded files themselves.

## Later

1. **Release 2:** Setlists.
2. **Release 3:** rehearsal polls, optional Google Calendar sync, notifications.
3. **After that:** a stem player with mute and solo, then automatic stem separation.
