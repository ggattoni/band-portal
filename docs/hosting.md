# Hosting

Band Portal runs as one container. There is no published image yet, so build it from the repository:

```bash
docker build -t band-portal .
```

## Settings

| Setting | Meaning |
|---|---|
| `BAND_PORTAL_URL` | The one address the portal answers on, such as `https://band.example.com`. It must use HTTPS and a hostname, except `http://localhost:8000` for trying it out. If it isn't set, the portal uses `http://localhost` with the port from `--port` (8000 by default). |
| `TZ` | The band's time zone, such as `Europe/Rome`. Everyone sees dates in it. If it isn't set, or the name isn't a known zone, the container uses UTC. |
| `/data` | Volume that holds the database. Use a local disk, not a network share. It must be writable by user 1000, or by the user you run the container as. |
| `FORWARDED_ALLOW_IPS` | Address of the proxy in front of the portal. The default, `127.0.0.1`, fits a proxy inside the same container. |

Choose the address before inviting anyone. Passkeys belong to it, so changing it means everyone adds theirs again.

If `FORWARDED_ALLOW_IPS` doesn't match your proxy, all visitors look like one address and share one limit on failed logins. Never set it to `*`: visitors could then fake their address.

## First admin

```bash
docker run -d --name band-portal -p 127.0.0.1:8000:8000 -v band-portal:/data -e BAND_PORTAL_URL=http://localhost:8000 band-portal
```

```bash
docker logs band-portal
```

Open the link from the log to create the first Admin, then add a passkey. The link works once, for 24 hours. Restart the container to get a new one.

## An Admin can't sign in

This signs the account out everywhere, removes its passkeys and prints a one-time link to set a new password:

```bash
docker exec band-portal band_portal reset-login USERNAME
```

## What the portal stores

Everything is in one SQLite database, `band-portal.db`, on the `/data` volume. While the portal runs there can also be files ending in `-wal` and `-shm` next to it. They belong to the database, so never delete them or copy the database without them.

**Lasting data** stays until someone changes or removes it: Members with their Instruments and roles, password hashes, passkeys with their names, and Songs with their moves, Votes and notes. Personal Notes are hidden from other Members, but anyone who can read the database or a backup can read them.

**Temporary data** only matters for a while:

| What | Works for |
|---|---|
| Sign-ins | 30 days |
| Invites, with the name of who they are for | 7 days |
| Setup and reset links | 24 hours |
| Unfinished passkey requests | 5 minutes |
| Failed login counts, with the username tried and the visitor's address | Forgotten after 24 hours of inactivity |

Expired entries no longer work, but may remain in the database until the next related activity, such as someone signing in or creating an invite. There is no cleanup job to set up.

## Backing up

The portal doesn't make backups yet. Make one regularly, and always before an upgrade. Stop the portal first, so that the copy is complete:

```bash
docker stop band-portal
```

```bash
docker run --rm -v band-portal:/data --entrypoint tar band-portal -C /data -cf - . > band-portal.tar
```

```bash
docker start band-portal
```

Keep the backup private and on another disk. It holds usernames, visitors' addresses, all notes, and hashes of passwords, links and sign-ins. Note your settings too, such as `BAND_PORTAL_URL`, because they aren't in the backup.

## Restoring

A restore takes the whole portal back to the moment of the backup, including who can sign in:

- Anything added since is gone, including new Members and passkeys.
- Old passwords and removed passkeys work again.
- Members blocked or removed as Admin since then have their access back.
- Sign-ins that were ended and links that were used or cancelled work again, if they haven't expired.

Restore into a new volume, so the current data stays untouched until you know the backup is good. Stop the portal, then unpack the backup:

```bash
docker stop band-portal
```

```bash
docker run --rm -i -v band-portal-restored:/data --entrypoint tar band-portal -C /data -xf - < band-portal.tar
```

Sign everyone out and cancel all links, so none of the old ones work again:

```bash
docker run --rm -v band-portal-restored:/data --entrypoint python band-portal -c "import sqlite3; db = sqlite3.connect('/data/band-portal.db'); db.executescript('DELETE FROM sessions; DELETE FROM links;')"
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
