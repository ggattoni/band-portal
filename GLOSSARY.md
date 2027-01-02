# Band Portal

The shared workspace of a single band: which songs it plays, the material members learn them from, and what it performs.

## Language

### People

**Band**:
The one group a portal belongs to, with its own name, logo and look.
_Avoid_: Group, team, tenant

**Member**:
A person in the band with an account on the portal.
_Avoid_: User, player, musician

**Admin**:
A Member who also manages accounts and Band-wide settings, and can add a Song in any Stage.

**Instrument**:
What a Member plays, or what a Stem or Sheet is for. A Member can have several.
_Avoid_: Role

### Songs

**Song**:
A piece of music the band is considering, learning, playing, or has stopped playing.
_Avoid_: Track, tune

**Stage**:
Where a Song stands with the Band: Proposed, Approved, Rehearsing, Repertoire, Archived (rejected) or Retired (no longer played).
_Avoid_: Status, column, state

**Proposal**:
A Song in the Proposed Stage, open for Votes.
_Avoid_: Suggestion, request

**Vote**:
One Member's yes, maybe or no on a Proposal. It informs the band's decision and never moves the Song.

**Shared Note**:
The single text about a Song that every Member can read and edit.
_Avoid_: Comment

**Personal Note**:
A Member's own text about a Song, visible only to them.

### Material

**Reference Track**:
The full-mix recording of a Song that the band learns from. A Song has at most one.
_Avoid_: Original, mix, master

**Stem**:
A recording of one isolated instrument or voice from a Song, time-aligned with the Song's other Stems. A Song can have several Stems for the same instrument, told apart by a label such as "solo".
_Avoid_: Track, channel

**Sheet**:
Written music for a Song, either for one instrument or as a full score.
_Avoid_: Score, tab, part

**Attachment**:
Any other file kept with a Song.

### Performing

**Gig**:
One live performance, with a name and, once known, a place, date and time.
_Avoid_: Live session, show, event

**Setlist**:
An ordered list of Songs and Dividers that several Gigs can use. A past Gig keeps its own copy.
_Avoid_: Live session, playlist

**Divider**:
A line of text between the Songs of a Setlist, such as “Encore”.
_Avoid_: Section, break
