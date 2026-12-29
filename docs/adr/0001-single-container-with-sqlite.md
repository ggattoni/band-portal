# Run as one container with SQLite

The portal runs as a single container that stores its data in SQLite and its uploaded files on a volume. It serves one band of a few people on a home server, so one process does all the writing, and one container with no database server is the easiest setup to install, back up and upgrade.

## Considered Options

- **PostgreSQL**: better when several processes write at once, which does not happen here. It would add a second container, credentials and major-version upgrades.
- **A separate worker container**: only useful for isolating heavy audio models, which the portal does not run yet.

## Consequences

- The database must be on a local disk path, not a network or FUSE mount where SQLite locking is unreliable.
- If automatic stem separation later needs its own container, that container must go through the portal rather than open the database. If it has to write directly, revisit this decision.
