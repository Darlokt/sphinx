Release 9.3.0 (in development)
==============================

Dependencies
------------

Incompatible changes
--------------------

* viewcode: Source providers must supply consistent module snapshots during
  a build. On incremental builds source and resolution callbacks can run
  before any document is read.

Deprecated
----------

Features added
--------------

* Builders: Read a single outdated document in the main process even with
  multiple jobs, avoiding a redundant transfer of the build environment.
* Events: Avoid formatting event arguments when debug logging is inactive.
* HTML: Reduce memory used to track files copied from ``html_extra_path``.
* HTML: Allow ``html-collect-pages`` handlers to request output collision
  checks and limit EPUB inclusion to pages generated in the current build.
* viewcode: Add rich source and source-location events, explicit whole-module
  source links, and a query for published source pages. Improve resolution of
  aliases, inherited members, properties, cached properties, and wrapped callables.
* viewcode: Reuse source analysis and raw syntax highlighting on incremental
  builds while refreshing source inputs, links, templates, and page callbacks.
  Share current object bindings across parallel reader merging and finalization,
  reduce persisted request data, and avoid repeated module dependency work.
  Share validated immutable source tags, cache final module-page names, and
  reuse backlink URI prefixes and acquired snapshots within each build.
* Add ``ModuleAnalyzer.find_definition()`` to select definition occurrences
  and property accessor ranges without changing ``find_tags()`` results.
  Viewcode uses runtime source lines to distinguish repeated classes
  and conditional implementations and skips ambiguous matches.

Bugs fixed
----------

* viewcode: Avoid repeatedly rewriting documents after unrelated warnings
  while retaining retries for failed HTML page writes in parallel builds.
* dirhtml: Quote special characters in page URLs, including links to
  virtual viewcode modules whose names contain a hash sign.
* Builders: Honor explicit rewrite requests from ``env-updated`` when
  building selected source files.
* HTML: Detect collisions between exclusive extension pages and copied
  extra files even when exclusion patterns match the source directory.
* viewcode: Refresh source links and backlink destinations in targeted builds
  and across output directories and file suffixes sharing doctrees.
  Track ZIP archives as source dependencies. Report failures to read or
  record pending link changes before writing.
* viewcode: Escape virtual module names in page titles and breadcrumbs.
* EPUB: Exclude nested doctree caches, build information backups and retired
  viewcode pages from the archive. Omit retired pages from navigation and
  the spine, and write documents replacing them during targeted builds.
  Match source backlinks to the IDs in the generated XHTML.
  Rebuild when ``viewcode_enable_epub`` changes.
* EPUB: Resolve equivalent ``epub_guide`` URIs to a single archive member
  and reject guide paths outside the output directory.

* #13303: viewcode: Apply ``highlight_options`` to source pages while
  preserving source line positions. Avoid caching recovered highlighting
  results that can bypass custom lexers.
* viewcode: Respect ``only`` conditions for source links and backlinks.
  Avoid refreshing obsolete source requests when rereading a document.
* pycode: Preserve physical line numbers for definitions following strings
  containing Unicode line separators.
* viewcode: Bound wrapper resolution and preserve class and named-export source
  identities. Tolerate unused unrenderable source tags from providers, and
  validate selected source ranges before writing HTML.
* pycode: Avoid treating continued matrix multiplication as a decorator for
  the following definition. Refresh cached definition indexes after the fix.
* pycode: Avoid accumulating duplicate property accessors on repeated parses.

* #14675, #6651: viewcode: Generate pages and navigation from actual source
  requests and use each description's target ID for backlinks, including
  when several modules re-export the same object.

* #14797: Add missing hyphen to CVE and CWE role formats.
  Patch by Hugo van Kemenade
* #14822: LaTeX: duplicate destination warnings for wrapped long
  code lines since fancyvrb 4.8.
  Patch by Jean-François B.
* #14831: LaTeX: fix a lualatex build failure for French documents
  compiled with babel-french v4.1b 2026-11-01.
  Patch by Jean-François B.
* #14873: LaTeX: array roll-back is fatal on early TeXLive2026
  not updated to the June 2026 LaTeX release; and longtable
  roll-back causes a benign hyperref warning.
  Patch by Jean-François B.
* #3705: LaTeX: Place figure reference anchors above images in
  topics and sidebars.
  Patch by akoroderdeniteenfeld-sudo

Testing
-------

LaTeX CI is now done on Ubuntu 26.04LTS (``Resolute``).

* #14690: Fix test isolation issues caused by shared test directories and
  inherited ``NO_COLOR`` and ``NO_COLOUR`` environment variables.
  Patch by Kilian Paul

Release 9.2.0 (released Oct 20, 2026)
=====================================

Dependencies
------------

* #14762: Drop Python 3.12 support.
  Patch by Adam Turner.
* #14767: Support `Docutils 0.23`_. Patch by Adam Turner.

  .. _Docutils 0.23: https://docutils.sourceforge.io/RELEASE-NOTES.html#release-0-23-2026-05-27

Release 9.1.1 (released Oct 19, 2026)
=====================================

Bugs fixed
----------

* #14465: LaTeX: PDF build crash since LaTeX June 2026 release if tables are
  styled with ``'colorrows'`` (which is the default).
  Patch by Jean-François B.
* #14229: Fix JavaScript search for languages whose stemmer class name
  does not match the language name, such as Chinese (which reuses the
  English stemmer) and Dutch (which uses the Dutch Porter stemmer).
  Patch by Hugo van Kemenade
* Fixed support for Python 3.16 alpha 0 (changes in the ``enum`` module).
  Patch by Adam Turner


Release 9.1.0 (released Dec 31, 2025)
=====================================

Dependencies
------------

* #14153: Drop Python 3.11 support.
* #12555: Drop Docutils 0.20 support.
  Patch by Adam Turner

Features added
--------------

* Add :meth:`~sphinx.application.Sphinx.add_static_dir` for copying static
  assets from extensions to the build output.
  Patch by Jared Dillard

Bugs fixed
----------

* #14189: autodoc: Fix duplicate ``:no-index-entry:`` for modules.
  Patch by Adam Turner
* #13713: Fix compatibility with MyST-Parser.
  Patch by Adam Turner
* Fix tests for Python 3.15.
  Patch by Adam Turner
* #14089: autodoc: Fix default option parsing.
  Patch by Adam Turner
* Remove incorrect static typing assertions.
  Patch by Adam Turner
* #14050: LaTeXTranslator fails to build documents using the "acronym"
  standard role.
  Patch by Günter Milde
* LaTeX: Fix rendering for grid filled merged vertical cell.
  Patch by Tim Nordell
* #14228: LaTeX: Fix overrun footer for cases of merged vertical table cells.
  Patch by Tim Nordell
* #14207: Fix creating ``HTMLThemeFactory`` objects in third-party extensions.
  Patch by Adam Turner
* #3099: LaTeX: PDF build crashes if a code-block contains more than
  circa 1350 codelines (about 27 a4-sized pages at default pointsize).
  Patch by Jean-François B.
* #14064: LaTeX: TABs ending up in sphinxVerbatim fail to obey tab stops.
  Patch by Jean-François B.
* #14089: autodoc: Improve support for non-weakreferencable objects.
  Patch by Adam Turner
* LaTeX: Fix accidental removal at ``3.5.0`` (#8854) of the documentation of
  ``literalblockcappos`` key of  :ref:`'sphinxsetup' <latexsphinxsetup>`.
  Patch by Jean-François B.
