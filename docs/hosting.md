# Hosting

Band Portal runs as one container. Images for 64-bit Intel and AMD computers are [published on GitHub](https://github.com/ggattoni/band-portal/pkgs/container/band-portal), one for each version, such as `v0.2.0`. `latest` is the newest:

```bash
docker pull ghcr.io/ggattoni/band-portal:latest
```

The commands below use this image. On other computers, such as a Raspberry Pi, build it from the repository under the same name:

```bash
docker build -t ghcr.io/ggattoni/band-portal:latest .
```

## Settings

| Setting | Meaning |
|---|---|
| `BAND_PORTAL_URL` | The one address the portal answers on, such as `https://band.example.com`. It must use HTTPS and a hostname, except `http://localhost:8000` for trying it out. If it isn't set, the portal uses `http://localhost` with the port from `--port` (8000 by default). |
| `TZ` | The band's time zone, such as `Europe/Rome`. Everyone sees dates in it. If it isn't set, or the name isn't a known zone, the container uses UTC. |
| `BAND_PORTAL_MAX_FILE_MB` | The largest file Members can upload or the portal downloads, in MB. The default is `200`. A proxy in front of the portal must allow uploads of this size too. |
| `BAND_PORTAL_YOUTUBE` | Set it to `off` to stop downloading Reference Tracks from YouTube. Links are still kept. |
| `/data` | Volume that holds the database, the files and the nightly backups. Use a local disk, not a network share. It must be writable by user 1000, or by the user you run the container as with `--user`. Otherwise the portal stops with `Permission denied`. |
| `FORWARDED_ALLOW_IPS` | Address of the proxy in front of the portal. The default, `127.0.0.1`, fits a proxy inside the same container. |

Choose the address before inviting anyone. Passkeys belong to it, so changing it means everyone adds theirs again.

If `FORWARDED_ALLOW_IPS` doesn't match your proxy, all visitors look like one address and share one limit on failed logins. The portal warns once if the client address is missing from a received `X-Forwarded-For` list. This is a hint, not a configuration check: a missing header produces no warning. When the proxy runs on the host and the portal in a container, the proxy address is usually the gateway of the container's network, not `127.0.0.1`. Never set it to `*`: visitors could then fake their address.

## First admin

```bash
docker run -d --name band-portal -p 127.0.0.1:8000:8000 -v band-portal:/data -e BAND_PORTAL_URL=http://localhost:8000 --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges --pids-limit 256 --memory 2g --init ghcr.io/ggattoni/band-portal:latest
```

The options from `--read-only` on aren't required, but they limit what an attacker could do with a flaw in the portal or in the tools it downloads with. Raise `--memory` if downloads of long videos fail.

```bash
docker logs band-portal
```

Open the link from the log to name the band and create the first Admin, then add a passkey. The link works once, for 24 hours. Restart the container to get a new one.

## Opening it to the internet

Anyone can find a public address, so expect strangers on the sign-in page. Before opening it:

1. Put a proxy with HTTPS in front, such as Caddy, nginx or [Tailscale Funnel](https://tailscale.com/kb/1223/funnel). Keep the portal's own port on `127.0.0.1`, as above, so that nobody can go around the proxy.
2. Set `BAND_PORTAL_URL` to the public address. Verify that the proxy forwards visitor addresses in `X-Forwarded-For` and that `FORWARDED_ALLOW_IPS` matches the proxy address as seen by the portal. Check `docker logs band-portal` for warnings.
3. Create the first Admin and add a passkey straight away.
4. Ask everyone to add a passkey. Members can then sign in without typing a password, but their passwords still work and should be strong and unique. Admins with a passkey must use it to sign in.
5. Set up backups on another disk.

Update often: pull the newest image and create the container again with the same settings and volume. A published image doesn't change, so it only gets security fixes for what's in it with the next version. To get them sooner, build the image yourself with `docker build --pull --no-cache`. If you don't need YouTube downloads, set `BAND_PORTAL_YOUTUBE` to `off`.

## YouTube downloads

The portal looks for new links in the background and downloads one at a time with [yt-dlp](https://github.com/yt-dlp/yt-dlp). YouTube changes often, and an older yt-dlp then stops working. If downloads that used to work fail with a reason that makes no sense, update the portal. If there's no newer version, build the image yourself, after updating yt-dlp with `uv lock --upgrade-package yt-dlp`. Members can always upload a recording instead.

You are responsible for having the right to download and share what the band uses.

## An Admin can't sign in

This signs the account out everywhere, removes its passkeys and prints a one-time link to set a new password:

```bash
docker exec band-portal band_portal reset-login USERNAME
```

## What the portal stores

Everything is on the `/data` volume:

- `band-portal.db` is the SQLite database, which also holds the band's logo. While the portal runs there can also be files ending in `-wal` and `-shm` next to it. They belong to the database, so never delete them or copy the database without them.
- `files/` holds the uploaded and downloaded files, unchanged but under random names. Their real names are in the database, so neither is useful without the other.
- `backups/` holds nightly copies of the database.

**Lasting data** stays until someone changes or removes it: the band's name, logo and color, Members with their Instruments, language and roles, password hashes, passkeys with their names, Songs with their moves, Votes, notes, YouTube links and files, and Gigs and Setlists with their places, dates and notes. Personal Notes are hidden from other Members, but anyone who can read the database or a backup can read them.

**Retry receipts** prevent a repeated submission from creating a duplicate or recreating something that was deleted. They store a submission ID, record IDs and a fingerprint of the submitted values, not the original text. Receipts for Gigs, standalone Setlists and Setlist duplicates remain in the database indefinitely, even after deletion. Divider receipts survive removal of the Divider but are deleted with its Setlist. Database backups include the receipts present when the backup was made.

**Temporary data** only matters for a while:

| What | Works for |
|---|---|
| Sign-ins | 30 days |
| Invites, with the name of who they are for | 7 days |
| Setup and reset links | 24 hours |
| Unfinished passkey requests | 5 minutes |
| Files in the trash | 30 days, then they are deleted for good |
| Failed login counts, with the username tried and the visitor's address | Forgotten after 24 hours of inactivity |

Expired entries no longer work, but may remain in the database until the next related activity, such as someone signing in or creating an invite. The portal empties the trash and removes unfinished uploads by itself. There is no cleanup job to set up.

While saving a file, the portal creates a temporary `.pending` marker. After an interruption, it checks marked files against the database at startup, keeping saved files (including trash) and removing unfinished ones. It leaves unmarked files alone even if an older database doesn't list them. Upload retry IDs are kept with their file records until those records are removed.

The portal refuses new files and postpones backups that would leave less than 500 MB of disk space, counting uploads, downloads and backups in progress, so that the database can still grow. A YouTube download needs twice the maximum file size while it runs. Leave room for one extra database copy: the oldest backup is removed only after the new one succeeds.

## Backing up

Every night at 3:00, or as soon as it runs again, the portal copies its database to `/data/backups`, named after the night the copy was due, and keeps the latest seven copies. Before checking available space it removes unfinished `band-portal-YYYY-MM-DD.part` backups and their SQLite sidecar files, even from previous nights. The copies help when something in the database goes wrong, but they don't contain the uploaded files and are on the same disk.

So also back up the whole volume regularly, and always before an upgrade. If you run the portal with `--user`, add the same option to every `docker run` below, here and under Restoring. Stop the portal first, so that the copy is complete:

```bash
docker stop band-portal
```

```bash
docker run --rm -v band-portal:/data --entrypoint tar ghcr.io/ggattoni/band-portal:latest -C /data -cf - . > band-portal.tar
```

```bash
docker start band-portal
```

Keep the backup private and on another disk. It holds the band's files, usernames, visitors' addresses, all notes, and hashes of passwords, links and sign-ins. Note your settings too, such as `BAND_PORTAL_URL`, because they aren't in the backup.

## Restoring

A restore takes the whole portal back to the moment of the backup, including who can sign in:

- Anything added since is gone, including new Members, passkeys and files.
- Old passwords and removed passkeys work again.
- Members blocked or removed as Admin since then have their access back.
- Sign-ins that were ended and links that were used or cancelled work again, if they haven't expired.

Restore into a new volume, so the current data stays untouched until you know the backup is good. Stop the portal, then unpack the backup:

```bash
docker stop band-portal
```

```bash
docker run --rm -i -v band-portal-restored:/data --entrypoint tar ghcr.io/ggattoni/band-portal:latest -C /data -xf - < band-portal.tar
```

To go back to one of the nightly copies instead, use the current files with the older database. Files added since that night stay on the disk, but the portal no longer lists them, and files that were deleted for good since then are listed but missing. With the portal stopped, copy the files and the nightly copy, with its real date, to a new volume:

```bash
docker run --rm -v band-portal:/from:ro -v band-portal-restored:/data --entrypoint sh ghcr.io/ggattoni/band-portal:latest -c "if [ -d /from/files ]; then cp -a /from/files /data/; fi && cp -a /from/backups /data/ && cp /from/backups/band-portal-2027-01-31.db /data/band-portal.db"
```

In both cases, sign everyone out and cancel all links, so none of the old ones work again:

```bash
docker run --rm -v band-portal-restored:/data --entrypoint python ghcr.io/ggattoni/band-portal:latest -c "import sqlite3; db = sqlite3.connect('/data/band-portal.db'); db.executescript('DELETE FROM sessions; DELETE FROM links;')"
```

Remove the old container, which keeps its volume, and start the portal as before with `-v band-portal-restored:/data`:

```bash
docker rm band-portal
```

Then, straight away:

1. Sign in as an Admin and block or change anyone whose access changed since the backup.
2. Create new reset links for Members whose password or passkey may have been stolen since then.
3. Invite new Members again.

Keep the same `BAND_PORTAL_URL`, or nobody's passkeys will work. Use the same version of the portal or a newer one: a newer version upgrades the database when it starts, and an older one refuses to open it.
