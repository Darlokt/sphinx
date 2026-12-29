"""Check output paths and track delivered links and cached highlighting."""

from __future__ import annotations

import json
import os
import tempfile
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, cast

from sphinx.errors import ExtensionError
from sphinx.ext.viewcode._shared import (
    _run,
    is_supported_builder,
)
from sphinx.locale import __
from sphinx.util import logging

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sphinx.application import Sphinx
    from sphinx.builders.html import StandaloneHTMLBuilder
    from sphinx.ext.viewcode._shared import (
        _PublicationPlan,
        _Run,
    )

logger = logging.getLogger(__name__)


def _check_output_paths(builder: StandaloneHTMLBuilder, planned: set[str]) -> None:
    """Reject source pages that would overwrite another planned output file."""
    paths = {
        builder.get_output_path(name).resolve(): name
        for name in builder.env.found_docs | builder.config.html_additional_pages.keys()
    }
    for pagename in sorted(planned):
        path = builder.get_output_path(pagename).resolve()
        if path in paths:
            raise ExtensionError(
                __('Viewcode output collision between %r and %r')
                % (paths[path], pagename)
            )
        paths[path] = pagename


def _link_signatures(
    builder: StandaloneHTMLBuilder, plan: _PublicationPlan
) -> dict[str, str]:
    """Describe both the source links and the IDs required in each document."""
    owners: dict[str, list[str]] = {}
    for (docname, request), (page, anchor) in plan.links.items():
        uri = builder.get_relative_uri(docname, page)
        owners.setdefault(docname, []).append(json.dumps((request, uri, anchor)))
    # An only condition can hide a target independently of its source link.
    for source_page in plan.pages.values():
        for docname, target in source_page.backlinks.values():
            owners[docname].append(json.dumps(target))
    return {
        docname: sha256('\n'.join(sorted(entries)).encode()).hexdigest()
        for docname, entries in owners.items()
    }


def _schedule_link_writes(
    app: Sphinx,
    builder: StandaloneHTMLBuilder,
    run: _Run,
    plan: _PublicationPlan,
) -> set[str]:
    """Mark changed documents pending on disk and return them for writing."""
    # The environment is shared across outputs and saved before writing. Its
    # current requests cannot tell us which links each output still contains.
    current = _link_signatures(builder, plan)
    path = _links_path(app)
    previous = _read_links(path)
    if previous is None:
        # Keep owners from before purge, including a removed last directive.
        previous = dict.fromkeys(run.previous_owners, '')
    changed = {
        docname
        for docname in previous.keys() | current.keys()
        if docname in app.env.found_docs
        and (
            previous.get(docname) != current.get(docname)
            or not builder.get_output_path(docname).is_file()
        )
    }
    if changed or previous != current:
        # A partial write can leave either version on disk. An empty signature
        # marks an owner awaiting confirmation in build_finished().
        try:
            _write_json(path, current | dict.fromkeys(changed, ''))
        except OSError as exc:
            msg = __('Cannot update viewcode link record %s before writing output: %s')
            raise ExtensionError(msg % (path, exc)) from exc
        run.pending_link_signatures = current
    return changed


def _links_path(app: Sphinx) -> Path:
    """Locate the link record for this output directory, builder and file suffix."""
    # Different file suffixes can leave independent sets of documents on disk.
    builder = cast('StandaloneHTMLBuilder', app.builder)
    key = sha256(
        b'\0'.join((
            os.fsencode(app.outdir.resolve()),
            builder.name.encode(),
            os.fsencode(builder.out_suffix),
        ))
    ).hexdigest()
    return app.doctreedir / f'viewcode-links-{key}.json'


def _read_links(path: Path) -> dict[str, str] | None:
    """Read delivered link signatures, returning None for a missing record.

    An unreadable record may be the last evidence of a retired link. Fail
    before writing any pages if its contents cannot be recovered.
    """
    try:
        data = json.loads(path.read_text(encoding='utf8'))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        msg = __('Cannot read viewcode link record %s: %s')
        raise ExtensionError(msg % (path, exc)) from exc
    if not isinstance(data, dict) or not all(
        isinstance(value, str) for value in data.values()
    ):
        raise ExtensionError(__('Invalid viewcode link record: %s') % path)
    return data


def _highlight_cache_dir(app: Sphinx) -> Path | None:
    """Allow the highlighting cache only within the doctree directory."""
    directory = app.doctreedir / 'viewcode' / 'highlight-v1'
    try:
        if directory.resolve().is_relative_to(app.doctreedir.resolve()):
            return directory
    except OSError:
        logger.debug('viewcode highlighting cache is inaccessible', exc_info=True)
    return None


def _read_highlight(path: Path, identity: str) -> str | None:
    """Return verified HTML or a cache miss for stale or unreadable entries."""
    try:
        if path.is_symlink():
            return None
        data = json.loads(path.read_text(encoding='utf8'))
        if (
            isinstance(data, dict)
            and data.get('identity') == identity
            and isinstance(body := data.get('body'), str)
            and data.get('sha256')
            == sha256(body.encode(errors='surrogatepass')).hexdigest()
        ):
            return body
    except (OSError, ValueError):
        logger.debug('viewcode highlighting cache miss: %s', path, exc_info=True)
    return None


def _write_highlight(path: Path, identity: str, body: str) -> None:
    """Save highlighted HTML and its checksum on a best-effort basis."""
    try:
        _write_json(
            path,
            {
                'identity': identity,
                'body': body,
                'sha256': sha256(body.encode(errors='surrogatepass')).hexdigest(),
            },
        )
    except OSError:
        logger.debug('viewcode could not cache highlighting: %s', path, exc_info=True)


def _write_json(path: Path, data: Mapping[str, str]) -> None:
    """Replace a JSON record only after its temporary file has been closed."""
    temporary: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf8',
            dir=path.parent,
            prefix='.viewcode-',
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream)
        temporary.replace(path)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                logger.debug('viewcode could not remove cache temporary: %s', temporary)


def _can_confirm_writes(app: Sphinx) -> bool:
    """Check whether write failures or warnings prevent confirming delivery."""
    if app.builder._write_failed:
        return False
    if not app._warncount:
        return True

    from sphinx.builders.dirhtml import DirectoryHTMLBuilder
    from sphinx.builders.epub3 import Epub3Builder
    from sphinx.builders.html import StandaloneHTMLBuilder

    # Other writers may report a failed write only through a warning.
    # Sphinx sets the exit status for -W after build-finished.
    return not app._fail_on_warnings and type(app.builder) in {
        StandaloneHTMLBuilder,
        DirectoryHTMLBuilder,
        Epub3Builder,
    }


def build_finished(app: Sphinx, exception: Exception | None) -> None:
    """Confirm pending links only after page collection and writing succeed."""
    run = _run(app)
    if exception is not None or app.statuscode or not run.collected:
        return
    if not _can_confirm_writes(app):
        return

    if not app._warncount and is_supported_builder(
        app.env._builder_cls, app.config.viewcode_enable_epub
    ):
        _prune_highlights(app)

    if run.pending_link_signatures is not None:
        try:
            _write_json(_links_path(app), run.pending_link_signatures)
        except OSError:
            # The dirty record remains in place and forces a retry next build.
            logger.debug('viewcode could not confirm delivered links', exc_info=True)


def _prune_highlights(app: Sphinx) -> None:
    """Remove unused highlighting entries after a successful build."""
    directory = _highlight_cache_dir(app)
    if directory is None:
        return
    try:
        for path in directory.glob('*.json'):
            if (
                len(path.stem) == 64
                and all(c in '0123456789abcdef' for c in path.stem)
                and path.stem not in _run(app).highlight_keys
            ):
                path.unlink(missing_ok=True)
    except OSError:
        logger.debug('viewcode could not prune highlighting cache', exc_info=True)
