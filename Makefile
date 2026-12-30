.PHONY: css dist serve verify fix lint lint-workflows format format-check type-check install test test-cov test-matrix test-matrix-cov texts pysentry docs docs-serve

# Verify - check everything without making changes
verify: lint format-check type-check lint-workflows

# Fix - automatically fix what can be fixed
fix:
	uv run ruff check --fix .
	uv run ruff format .

# Individual targets
lint:
	uv run ruff check .

format-check:
	uv run ruff format --check .

format:
	uv run ruff format .

type-check:
	uv run ty check

lint-workflows:
	uv run actionlint .github/workflows/*.yml
	uv run zizmor --min-severity low .github/workflows

# Build the stylesheet
css:
	uv run tools/build_css.py

# Collect the texts to translate. Then fill in what is empty in the .po files.
texts:
	mkdir -p .cache
	uv run pybabel extract -F babel.cfg -k N_ --add-location=file -o .cache/texts.pot src/band_portal
	uv run pybabel update -N --ignore-obsolete --no-wrap -l it -i .cache/texts.pot -o src/band_portal/locales/it.po

# Build the source archive and wheel into dist/
dist:
	uv build --clear

# Run the portal on this computer at http://localhost:8000
serve: css
	uv run band_portal serve

# Install all dependencies
install:
	uv sync --all-groups

# Run tests on the working tree
test: css
	uv run pytest tests/ -v

# Run tests with coverage on the built package, as users get it.
# uv doesn't notice code changes when it caches builds, hence --reinstall-package.
test-cov:
	uv run --isolated --no-editable --reinstall-package band_portal pytest --cov --cov-report=xml --cov-report=term-missing

# Run tests across all Python versions
test-matrix: css
	uv run hatch test --all

# Run tests with coverage across all Python versions
test-matrix-cov: css
	uv run hatch test --all --cover


# Dependency vulnerability scanning. The ignored problem is in Pillow's ImageMath,
# which the portal doesn't use. It fails again once there's a version with the fix.
pysentry:
	uv run pysentry-rs --ignore-while-no-fix GHSA-rr9w-vmjp-9cg9


# Documentation
docs:
	uv run zensical build --strict

docs-serve:
	uv run zensical serve
