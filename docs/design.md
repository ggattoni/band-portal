# Design

Band Portal is a self-hosted web portal for one band. Members propose songs, vote on them, and find the recordings, stems and sheet music they need to learn them. Terms are defined in the [glossary](https://github.com/ggattoni/band-portal/blob/main/GLOSSARY.md).

## Principles

- **Phone first.** Screens are designed for a phone and scale up to a desktop.
- **Browser only.** There is no app to install and no offline mode.
- **Self-hosted.** Fonts and scripts are bundled. Outside services are optional, and the portal keeps working without them.
- **Uploads are precious.** Files are kept exactly as uploaded, and nothing is deleted as a side effect of something else.

## Features

### Look

- Dark slate with one accent color, which the Band chooses, set in Instrument Sans.
- The current tab is underlined so it stands out even when the accent matches the other tabs.
- Home and the Song page put the Member's own parts first.
- The Songs screen has a row of Stage buttons above a grid of covers, so every Stage is one tap away.

### Accounts

- On first start, the container log shows a one-time setup link that creates the first Admin.
- Admins invite Members with a one-time link, and can note who it is for. The Member picks a username and password. Password resets use the same kind of link, so no email server is needed.
- Each Member can set several Instruments and chooses English or Italian. Until they choose, and on pages that work without signing in, the portal follows the browser.

### Login security

The login page may be reachable from the public internet, so login is designed for that.

- **Passkeys:** Members can add passkeys, including ones kept in a password manager, and then sign in without a password. Each can have an optional name, seen only by its owner. The portal doesn't guess one from the device, because a password manager can share a passkey between devices. An Admin must add a passkey before using Admin features, and only a Member who has one can be made an Admin. Otherwise a stolen password would be enough to add the first passkey and take over the Band. Removing a passkey signs the Member out everywhere else, because the lost device may still be signed in. There are no authenticator-app codes.
- **Admins and passwords:** once an Admin has a passkey, their password alone no longer signs them in. An Admin who loses every passkey starts again with a command on the server.
- **Passwords:** at least 12 characters, checked against a bundled list of common passwords, and stored with Argon2id.
- **Links:** setup and reset links last 24 hours, invites 7 days, and each works once. There is no public sign-up. Creating a reset link locks the account at once: its password, passkeys and sessions stop working until the link is used. Admins can only be reset on the server.
- **Recent sign-in:** changing a password, passkeys or Members needs a sign-in from the last 15 minutes. Pages ask for it before showing those forms. If a form still arrives too late, nothing is changed or kept, and the portal says so.
- **Leaving the band:** Blocking a Member signs them out at once and removes any Admin role. Unblocking restores membership, not the role. Only active Members can be promoted. Repeating a role or membership change that already took effect leaves sessions, invites and reset links intact.
- **Guessing:** repeated failures slow down further attempts by one visitor at one account, by one address at any account, and by everyone together at one account. The last limit is much higher, so that failing on purpose isn't an easy way to keep a Member out. Passkeys work even while passwords are blocked. Messages never reveal whether a username exists.
- **Sessions:** last 30 days, kept on the server and revocable, in `HttpOnly`, `Secure`, `SameSite` cookies. A password reset signs the Member out everywhere. Changing a password keeps passkeys, and the portal says so, in case someone else added one. Every change is protected against requests forged by other sites.
- **Files:** every upload and download needs a login, and uploaded files are never served in a way that lets them run as web pages.
- **Overload:** a visitor who stops sending is cut off and only a few passwords are checked at once. One recording is measured at a time and up to two can wait. Waiting, starting the process and measuring share a two-second budget. If the queue is full or time runs out, the recording is saved without a duration. The operating system may take extra time to finish starting or stopping the process. This doesn't stop an attack from many computers at once.
- **Address:** passkeys need HTTPS and belong to one hostname. The host sets the portal's public address, and changing it means registering passkeys again.

### Songs

- Only the title is required. A Song with the same title, ignoring case, accents and punctuation, shows a warning that can be passed, both when adding a Song and when renaming one. Any Member can correct the title and artist.
- Members add Songs as Proposals. Proposing counts as a yes, which can be changed. Admins can add a Song in any Stage.
- Any Member can move a Song to any Stage. Every move is recorded with who made it and when. Moving a Song keeps its Votes, so moving it by mistake loses nothing.
- Members vote yes, maybe or no on Proposals and can change their Vote. Votes never move a Song. Blocked Members' Votes don't count.
- Each Song has a Shared Note, and a Personal Note per Member. Notes keep their spaces and line breaks and use an equal-width font, so chords stay above their words unless a line is too long for the screen and wraps. If someone else saved the Shared Note, or the title and artist, first, the portal shows both versions instead of overwriting one.
- Songs can't be deleted. Mistakes go to Archived.
- Until Songs have pictures, each gets a cover drawn from its number.
- The home screen starts with the next Gig, then the Songs the Band is rehearsing and what there is for the Member's own Instruments, followed by Proposals that need their Vote and recently added material. The Songs tab shows how many Votes are waiting.

### Material

- **Reference Track:** uploaded, or downloaded from a YouTube link. The link is saved at once and the download runs in the background. It retries while there is no connection or YouTube has an outage, when a download gets stuck, or when the media server sends no data. If the video is unavailable, it stops and shows the reason, and any Member can try again or change the link. An uploaded file always wins over a download, and the link is then only kept. A link can also be given when adding a Song. The host can turn downloads off.
- Downloads prefer audio alone, but can extract it from a video within the same file limit. Known damaged or incomplete sources and recordings materially shorter than the reported duration are rejected before replacing the current track. When the source duration is unknown, the portal accepts playable audio but can't check its full length.
- **Stems:** WAV, FLAC, MP3, M4A or OGG, each with an Instrument and an optional label. The portal warns when a Stem's length differs from the others. Stems can be downloaded together as a ZIP. The instrument is guessed from the file's name and can be corrected.
- **Sheets:** PDF, opened in the browser, or MusicXML, download only.
- **Attachments:** any other file, download only.
- A Song page shows material for the Member's own Instruments first.
- Any Member can add files, but only one Reference Track at a time. Only the uploader or an Admin can replace or delete them. Deleted and replaced files stay in the Song's trash for 30 days, and whoever may delete a file may restore it.
- If two uploads compete for the same Reference Track, the first to finish wins. The portal checks for manual changes since the form opened, both before receiving the file and before saving it. Adding, replacing, deleting or restoring a track invalidates older forms, even if the Song ends up with no track again. An upload takes precedence over an automatic YouTube download that finishes meanwhile.
- Replacing a Stem or Sheet also checks for changes to its Instrument or label at both points, so a replacement can't undo a correction made since the form opened.
- Each part takes one Instrument, without commas. Use the label for details such as “left hand”. If an upload already succeeded but its reply was lost, retrying with different details asks the Member to edit the saved file instead.
- A Song and its optional YouTube link are saved together. Changing or removing a link checks that it hasn't been replaced. If the recording was deleted or a different one restored, the page explains this and offers to download the saved video again rather than silently undoing the change.
- Members can cancel an upload and retry without sending successful files again. Each selection has its own ID, so retrying after a lost reply doesn't create a second file. Selecting the same file again starts a new upload. The portal checks the Member's session and permissions again before saving. Oversized files don't prevent other files from being uploaded.
- Restoring a downloaded recording invalidates older link forms and cancels any pending replacement. Changing or removing the link or uploading a track also stops a running download. Saving an unchanged, completed link while an upload is in use doesn't schedule another download. The original video is linked when it differs from the saved link. A missing file can't be restored from the trash, but a missing download can be fetched again from its saved link.
- The downloader skips formats known to exceed the limit before choosing a recording. An unexpected job failure postpones that job rather than holding up other Songs, provided the database can record the retry.
- Files are limited to 200 MB each by default, and refused before the disk is full.
- The portal doesn't check that files are what their names say. It only opens audio and PDF in the browser, and everything else is a download.

### Gigs and setlists

- A Setlist is reusable: several Gigs can use the same one. It holds Songs in any Stage and Dividers such as “Encore”, in the order they're played. A Song appears in it once. To change it for one night, duplicate it.
- A Gig needs only a name. Its place, date, start time and note are optional, and it has one Setlist or none. Gigs without a date are listed under “Date to be decided”.
- If a chosen Setlist disappears, the Gig form shows that warning alongside any other validation error. Choose a replacement or explicitly select “None yet” before saving. This is an explicit choice, even if it matches the previous selection. A conflicting assignment by another Member requires review.
- Any Member can create, change and delete both. Deleting is for good, and a Setlist can't be deleted while a Gig to come uses it.
- Songs that aren't in the repertoire show their Stage, and the page counts them. Nothing stops anyone from adding them.
- Each Song can have a note that belongs to that Setlist only. What matters for one night goes in the Gig's own note.
- The length is an estimate from the Reference Tracks, in total and after each Divider, and says how many Songs have no known length. It doesn't include pauses.
- **Past Gigs** keep what was played. A Gig is past once its day ends in the Band's time zone. Just before a shared Setlist is changed or deleted, every past Gig still showing it gets its own copy, which Members can correct without affecting other Gigs. Nothing has to run at midnight for this.
- A past Gig moved to a future or undecided date, or to today, follows the shared Setlist again. If that no longer exists, its copy becomes a shared one. Whenever a copy would be lost, the page warns first, and again if someone corrected the copy meanwhile. The warning names the shared Setlist when the Gig will return to it. If that destination disappears during editing, the Gig stays unchanged until the Member reviews and confirms sharing the historical copy. A correction to that copy requires fresh confirmation.
- Duplicate copies only the displayed revision. If the Setlist changed, review it first. Retrying the same submission returns the original duplicate, even if the source has since changed, and never recreates a deleted duplicate.
- Removing a Song with a saved Setlist note requires checking a confirmation box, even without JavaScript. Removing a Song without a note or a Divider needs no confirmation.
- A move refreshes the browser tab title. With JavaScript, moving or removing an entry, renaming the Setlist or saving another field keeps a pending separate Divider draft and confirmation, even when the text is empty. Leaving the editor warns before discarding it. If the original Divider disappears, its review link disappears too.
- One version covers a whole Setlist. Saving from an older page changes nothing, says so and keeps what was typed. Adding Songs appends to the same Setlist even from an older page. A past Gig's copy that becomes shared gets a new ID so old correction forms cannot change it.
- Deleting a Gig or Setlist requires a confirmation checkbox even without JavaScript and checks its version. Deleting a Gig with its own copy also requires confirming that exact copy and version. Viewing and printing read the heading and songs together.
- If the Setlist changes again during a move, queued moves stop. Finish or cancel a drag before using keyboard moves or saving. Wait for moves to finish before printing, duplicating or leaving the editor. The editor warns before discarding unrelated drafts or leaving with a save in progress.
- With JavaScript, Gig and Setlist forms warn before discarding edits and retain drafts if the session expires. Sign in using the link in another tab, then retry. Reverting a field to its saved value clears its warning.
- This includes new Setlist names and selections in the Song picker. Reloading an editor does not repeat an earlier success notice. If someone edits a Gig again while the saved page is loading, the form stays available to copy, even when starting a new Setlist.
- Each new Gig form has a submission ID. Retrying the same form after a lost reply returns the original Gig or its new Setlist without creating another. If the details differ or the Gig has changed, check the Gig first: the draft stays on the form. A retry cannot recreate a deleted Gig. Use a fresh form for a separate Gig.
- Creating a standalone Setlist or starting one while editing a Gig also uses a submission ID. Separate forms can still create Setlists with identical names. Confirming the loss of a historical copy applies only to the Gig revision, copy ID, copy revision, Setlist choice and past or upcoming status shown in the warning.
- Retrying a Divider insertion after a lost reply returns the same Divider, even if it moved. The editor tracks the submission ID from the moment it sends the request. If the outcome is uncertain, including when the page fails to load after the insertion, the ID survives other saves even if the text is cleared. A separate submission can intentionally use the same text. If a Gig edit that started a Setlist already succeeded and the retry differs, review the saved Gig and open a fresh edit with the draft details and the saved Setlist. Opening it saves nothing.
- If a retry of a new Gig, Setlist or Divider cannot reuse an earlier result, the form keeps the draft and links to the original if it still exists. Check the separate creation option to submit the draft as a new record. That operation has its own submission ID so it can also be retried safely. A validation failure keeps both IDs and the link but requires checking the option again.
- After a move or a refused save, if someone changed a Setlist name, Divider or Song note with a draft, the editor shows both values and requires confirmation to overwrite the saved one. The server checks the reviewed revision even without JavaScript. A further change requires fresh confirmation. If selected Songs disappear during a save, the picker keeps the missing selections for review and marks the Songs already present.
- Opening a different resource after a save keeps the previous page in browser history. Cancelling Back or Forward returns to the original entry, including across several pages or a fragment link. Saving on the same page does not add history entries. With JavaScript, refusals bring the error into view and focus it, including after a full page load. Reloading opens the Gig or Setlist rather than repeating a refused action.
- The editors show progress while saving. After 30 seconds they stop waiting without retrying. Check whether the change reached the portal before trying again. If a Gig or Setlist disappears, or a Setlist edit is replaced before the page refreshes, the submitted text remains available to copy.
- Corrections check that the Gig and the displayed Setlist still match. The Setlist editor, Song picker and next Gig readiness count each read related data from a single database snapshot.
- Shared Setlists with the same name show their numbers wherever they appear. If a numbered label matches an existing name, the number is repeated until the label is unique. Printed Songs with the same title include the artist when known.
- Songs are ordered by dragging a handle or with buttons, which also work without JavaScript. Each move is saved at once.
- The printed page has large titles, Dividers and notes, which can be hidden. The browser's print dialog can save it as a PDF.
- Home shows the next Gig, and a Song's page lists the shared Setlists it's in.

### Band identity

- The first Admin names the Band while creating their account. Admins can change the name, logo and accent color later, from their Account page. If another Admin changed the name or color meanwhile, the portal says so instead of overwriting it.
- The accent is lightened when text in it would be hard to read. The form keeps the color as it was chosen.
- The logo can be a PNG, JPEG or WebP picture. The browser shrinks it and turns it into a small PNG before sending it. The server checks the PNG and saves only its pixels, without hidden data such as where a photo was taken.
- Replacing or removing the logo requires JavaScript and takes effect immediately without discarding edits to the name or color. The name and color can still be saved without JavaScript.
- Retrying a logo change after a lost reply succeeds if the logo already matches the request. If another logo has taken its place, the Admin must reload before replacing it.
- If a logo request takes longer than 30 seconds or needs a new sign-in, the form stays open. The Admin can sign in again in another tab and retry.
- The name and logo are visible to everyone who can open the login page. The logo is also the page's icon.

### Languages

- Everything the portal writes is in English or Italian, including dates, sizes and reasons for refusing something. What Members write is never translated, and neither are YouTube's own reasons for a failed download.
- The downloader records which reasons came from YouTube. For older failures without that information, the portal recognizes its own former messages and keeps the original size limit when translating them.
- The usual Instruments are stored the same way whichever language they are typed in, so a Stem added as “Chitarra” is among the parts of a Member who plays “Guitar”. Upgrading also merges these spellings for existing Members and updates existing parts. Other Instruments are kept as typed.
- The server's log and commands are in English.

## Technology

- Python 3.12, FastAPI and Jinja2, with a little plain JavaScript and Tailwind built by its standalone CLI. No Node toolchain.
- gettext translations, read from a text file with Babel, which also writes dates and numbers. A test fails when a text has no translation.
- Dates use one time zone for the whole Band, set by the host, so everyone sees the same day.
- One container with SQLite. See [ADR 0001](adr/0001-single-container-with-sqlite.md).
- Uploads are written straight to disk, and only once the Member is known to be signed in. One thread handles downloads, while another empties the trash and makes backups independently. yt-dlp runs as a separate process and only ever gets the id of a video, never the text of a link.
- The database is backed up nightly and seven copies are kept. Hosts back up the uploaded files themselves.

## Later

1. **Release 3:** rehearsal polls, optional Google Calendar sync, notifications.
2. **After that:** a stem player with mute and solo, then automatic stem separation.
3. A stage mode for reading a Setlist from a phone while playing.
