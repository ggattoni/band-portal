# Band Portal

[![CI](https://github.com/ggattoni/band-portal/actions/workflows/ci.yml/badge.svg)](https://github.com/ggattoni/band-portal/actions/workflows/ci.yml)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![ty](https://img.shields.io/badge/type--checked-ty-blue?labelColor=orange)](https://github.com/astral-sh/ty)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/ggattoni/band-portal/blob/main/LICENSE)
[![Renovate](https://img.shields.io/badge/renovate-enabled-brightgreen.svg?logo=renovate)](https://docs.renovatebot.com/)

A self-hosted web portal for one band: propose songs, vote on them, keep the recordings, stems and sheet music everyone needs to learn them, and plan gigs with setlists.

**Status:** early development. Accounts, songs, votes, notes, recordings, sheet music, gigs, setlists and the band's own look work, in English and Italian. See the [design](docs/design.md) and [how to host it](docs/hosting.md).

## Development

### Prerequisites

- Python 3.12
- [uv](https://docs.astral.sh/uv/) for package management
- [ffmpeg](https://ffmpeg.org/) (including ffprobe) for the test suite and YouTube downloads
- Google Chrome for the Playwright editor tests (headless, no running portal needed)
- [Deno](https://deno.com/) 2.3 or later for live YouTube downloads only

### Setup

```bash
git clone https://github.com/ggattoni/band-portal.git
cd band-portal
make install
```

### Running the Portal

```bash
make serve
```

Open the link it prints. Data goes in `data/`.

### Running Tests

```bash
make test

# Gig and setlist browser tests (includes a temporary localhost portal)
make css
uv run pytest tests/test_setlist_browser.py

# With coverage
make test-cov

# On every Python version in the CI matrix
make test-matrix
```

### Code Quality

```bash
# Run all checks (lint, format, type-check, workflow lint)
make verify

# Auto-fix lint and format issues
make fix
```

### Prek

```bash
prek install
prek run --all-files
```

### Documentation

```bash
make docs-serve
```

## Dependency Updates

This project uses [Renovate](https://docs.renovatebot.com/) to keep dependencies up to date automatically. Renovate will open pull requests when new versions of dependencies are available.

To enable it, install the [Renovate GitHub App](https://github.com/apps/renovate) and grant it access to this repository.

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.
