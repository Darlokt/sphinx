:mod:`sphinx.ext.viewcode` -- Add links to highlighted source code
==================================================================

.. module:: sphinx.ext.viewcode
   :synopsis: Add links to a highlighted version of the source code.
.. moduleauthor:: Georg Brandl

.. versionadded:: 1.0

.. role:: code-py(code)
   :language: Python

Viewcode finds the source definitions of documented Python objects, such as
:rst:dir:`py:class` and :rst:dir:`py:function` descriptions. For each definition
it finds, viewcode adds a ``[source]`` link to the description and generates a
highlighted source page for its module. A ``[docs]`` backlink leads to an existing
documentation target when one is available. Extensions can also request a
whole-module source page without documenting an individual object.

.. warning::

   By default, viewcode imports modules to resolve objects and obtain source.
   Any import side effects can therefore run during ``sphinx-build``.

   If you document scripts (as opposed to library modules), make sure their
   main routine is protected by a ``if __name__ == '__main__'`` condition.

   To supply source without viewcode importing the module, use the
   :event:`viewcode-find-source-info` or :event:`viewcode-find-source` event.

   If :confval:`viewcode_follow_imported_members` is enabled, also supply object
   locations through :event:`viewcode-resolve-source` or
   :event:`viewcode-follow-imported` to avoid runtime imports during resolution.
   Other extensions, such as :mod:`sphinx.ext.autodoc`, may still import modules
   independently.

Viewcode supports HTML builders such as ``html``, ``dirhtml``, ``applehelp``,
``devhelp``, ``htmlhelp`` and ``qthelp``. It does not support ``singlehtml``.
For EPUB, see :confval:`viewcode_enable_epub`.

Configuration
-------------

.. confval:: viewcode_follow_imported_members
   :type: :code-py:`bool`
   :default: :code-py:`True`

   If this is ``True``, viewcode resolves Python object descriptions to their
   implementation module and source name. It first emits
   :event:`viewcode-resolve-source`, then :event:`viewcode-follow-imported` if
   no location was supplied, and finally uses runtime inspection if neither
   event resolves the object.

   If this is ``False``, viewcode uses the module and name from the description
   directly. Explicit requests made with :func:`make_source_link` always use
   the supplied source identity without following imported members.

   .. versionadded:: 1.3

   .. versionchanged:: 1.8
      Renamed from ``viewcode_import`` to ``viewcode_follow_imported_members``.

.. confval:: viewcode_enable_epub
   :type: :code-py:`bool`
   :default: :code-py:`False`

   Set this to ``True`` to include source pages in EPUB books.
   Sphinx included these pages by default through version 1.4.

   .. versionadded:: 1.5

   .. warning::

      Viewcode generates pages outside the table of contents. Some EPUB readers
      ignore links to these pages or render them incorrectly. Including them can
      also cause `EPUBCheck <https://github.com/IDPF/epubcheck>`_ warnings.

.. confval:: viewcode_line_numbers
   :type: :code-py:`bool`
   :default: :code-py:`False`

   If set to ``True``, inline line numbers will be added to the highlighted code.

   .. versionadded:: 7.2

Source requests and build behavior
----------------------------------

.. versionchanged:: 9.3

   Source pages are generated for successful object links and explicit
   whole-module requests. Merely analyzing a module does not publish a page.
   Unavailable modules do not appear in the source overview or breadcrumbs.

Viewcode keeps each document's references independently. If the same definition
is documented more than once, its source page contains one ``[docs]`` backlink,
chosen by sorting the actual ``(document name, target ID)`` destinations.
Only requests visible under the current builder's :rst:dir:`only` conditions
contribute to source pages. A source link can have no backlink if its target
is hidden or the description uses ``:no-index:``.

Imported and inherited members use their implementation's source identity,
which may differ from the name used in the documentation. Standard callable
wrappers are followed through ``__wrapped__`` to the original definition.
Wrapper discovery uses explicitly present metadata and stops at cycles or
excessively long chains. Attributes manufactured solely through dynamic lookup
are not treated as wrapper metadata.

For repeated definitions, runtime inspection uses the class or function's
source line to locate the implementation. If the line is unavailable or
matches no compatible definition and several candidates remain, viewcode
omits the link. Without runtime hints, for example when following imported
members is disabled, Python source analysis selects the last occurrence.
Other named exports can use matching source tags from their implementation
module.

Properties prefer their getter, then their setter or deleter when no getter
exists. Cached properties use their underlying function. Additional occurrences
of a definition, such as a property's getter and setter, can have line-suffixed
source fragments. The last definition keeps the original fragment.

Incremental builds and publication
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Use a clean output directory before publishing to avoid distributing obsolete
source files. When a module loses its last request, it disappears from the
source overview, but old files can remain on disk. Keep generated pages
separate from :confval:`html_extra_path` and other extensions' pages.

The EPUB builder omits retired viewcode pages from the archive, including
when :confval:`viewcode_enable_epub` is turned off. Start with a clean output
directory when upgrading from a version that did not mark generated pages.

Viewcode regenerates source pages on every supported HTML build. It records
known source files as document dependencies. For modules imported from a ZIP
file, the archive is the dependency.

If a source link or the destination of a backlink changes, viewcode requests
that the affected document be written even when building selected files.
For example, enabling a tag can make an :rst:dir:`only` block containing the
backlink destination visible while leaving the source link unchanged.

Viewcode tracks links in the doctree cache separately for each output
directory, builder and file suffix. If it cannot read an existing
record or mark changed documents for a possible retry, the build stops
before writing output. If a record is corrupt, remove it and rebuild all
documents with :option:`sphinx-build -a`.

The built-in HTML, directory HTML and EPUB builders retry pending link
changes if rendering or writing a page fails, including in a parallel build.
Unrelated warnings do not trigger this retry unless warnings are treated
as errors.

Viewcode queries source providers and resolves live Python objects again on
subsequent builds. It reuses analysis when the source is unchanged. A process
running multiple builds keeps Python's imported modules. Editing a re-export
on disk does not replace an already imported object. Start a fresh process
to pick up such changes, or supply current bindings through
:event:`viewcode-resolve-source`.

Syntax highlighting
~~~~~~~~~~~~~~~~~~~

Viewcode uses :confval:`highlight_options` for the requested lexer. To keep
line numbers and links aligned with the file, source pages always disable
``stripnl`` and ``stripall``. Ordinary code blocks keep their configured
behavior. Custom highlighters must preserve the source lines inside the
HTML ``<pre>`` element.

Viewcode may reuse syntax highlighting for Python and plain text. Links,
templates and page callbacks are refreshed on every build. Custom lexers
and formatters still run on every build. Missing or invalid highlighting
entries are recomputed automatically.

Extension interfaces
--------------------

.. versionadded:: 9.3

.. py:type:: SourceTag

   A tuple ``(kind, first_line, last_line)``. The kind is ``'class'``, ``'def'``,
   or ``'other'``. Lines are one-based and inclusive. Tag names are source
   identities and may include aliases supplied by the extension.
   When following a runtime object, viewcode uses the provider's tag for
   the documented name if present, then the implementation name. An explicit
   :class:`SourceLocation` or :func:`make_source_link` selects the named tag
   directly.

.. autoclass:: sphinx.ext.viewcode.SourceInfo
   :members: code, tags, filename, lexer

.. autoclass:: sphinx.ext.viewcode.SourceLocation
   :members: module, fullname

   :param module: Module containing the implementation.
   :param fullname: Source-tag name within that module.

.. autofunction:: sphinx.ext.viewcode.make_source_link

   Call this function from a directive or a :event:`doctree-read` handler.
   Supply a dotted module name with nonempty components and no slashes,
   backslashes or null characters. Pass the original name, including any
   Unicode characters, without URL encoding.
   The module name ``index`` is reserved for the overview. With ``dirhtml``,
   ``sample`` and ``sample.index`` also share an output path and cannot both
   be published.

   If the supplied ``target_id`` is missing from the document when collection runs,
   viewcode warns (``viewcode.target``) and omits the backlink. The source link
   can still be generated. Whole-module requests do not take an object target.

.. autofunction:: sphinx.ext.viewcode.get_source_pages

   For example, the module ``package.core`` maps to ``'_modules/package/core'``.

Source providers
~~~~~~~~~~~~~~~~

.. versionchanged:: 9.3
   Prepare provider data by :event:`builder-inited`. On incremental builds,
   all four events below can run before a document is active. Use the supplied
   module and member names. For document-specific links, call
   :func:`make_source_link` while reading the document.

For each event, all handlers run and the first non-``None`` result in priority
order wins. Return ``None`` to defer. Each reader reuses successful and
unsuccessful lookups within a build. Viewcode retries lookups on subsequent
builds. Refresh any provider caches when their inputs change.

Resolving an object
^^^^^^^^^^^^^^^^^^^

When :confval:`viewcode_follow_imported_members` is enabled, viewcode tries
these events in order, then inspects the live Python object if neither event
resolves it. An explicit :func:`make_source_link` request skips both events.

.. event:: viewcode-resolve-source (app, modname, fullname)

   .. versionadded:: 9.3

   Return a :class:`SourceLocation` identifying both the implementation module
   and its source-tag name. This skips :event:`viewcode-follow-imported`.

.. event:: viewcode-follow-imported (app, modname, attribute)

   .. versionadded:: 1.8

   Return the name of the implementation module. Viewcode retains the documented
   attribute name.

   :param app: The Sphinx application object.
   :param modname: The name of the module that the attribute belongs to.
   :param attribute: The name of the member to follow.

Readers must agree on the location of each object. Conflicting results,
including an available and an unavailable object, raise
:class:`~sphinx.errors.ExtensionError` after parallel readers have joined.

Supplying module source
^^^^^^^^^^^^^^^^^^^^^^^

Viewcode tries these events in order, then uses Python source analysis if
neither provides source.

.. event:: viewcode-find-source-info (app, modname)

   .. versionadded:: 9.3

   Return a :class:`SourceInfo` snapshot. This skips :event:`viewcode-find-source`.

.. event:: viewcode-find-source (app, modname)

   .. versionadded:: 1.8

   Return a ``(code, tags)`` tuple containing the decoded source and a dictionary
   mapping source names to :py:type:`SourceTag` tuples.

   :param app: The Sphinx application object.
   :param modname: The name of the module to find source code for.

Both events must provide a complete, consistent snapshot of each module during
a build. A successful snapshot takes precedence over an unavailable result.
Conflicting successful snapshots raise :class:`~sphinx.errors.ExtensionError`
after parallel readers have joined.

Viewcode checks tag names, kinds and coordinate types when accepting a
snapshot. It checks ranges and nesting only for definitions selected for
output, before writing HTML. Unused tags can have out-of-file coordinates.
Selected ranges must be positive, ordered and start within the source.
Viewcode clips an end beyond the file to the last line. Ranges can be nested
or disjoint. Ranges 1–3 and 2–4 cross and raise
:class:`~sphinx.errors.ExtensionError`.

Coordinates count physical lines starting at one. LF, CRLF and CR each mark
one line ending. A final line ending does not add another line. Empty source
counts as one empty line. Form feeds and Unicode line separators within a
line are preserved.

Requesting a whole module
~~~~~~~~~~~~~~~~~~~~~~~~~

This extension links to a non-importable example file from the
``examples`` document.

.. code-block:: python

   from docutils import nodes
   from sphinx.ext.viewcode import SourceInfo, make_source_link

   def find_example_source(app, modname):
       if modname == 'examples.demo':
           filename = app.srcdir / 'examples' / 'demo.py'
           return SourceInfo(
               filename.read_text(encoding='utf8'), {}, filename, 'python'
           )
       return None

   def add_example_link(app, doctree):
       if app.env.docname == 'examples':
           paragraph = nodes.paragraph()
           paragraph += make_source_link(app, 'examples.demo')
           doctree += paragraph

   def setup(app):
       app.setup_extension('sphinx.ext.viewcode')
       app.connect('viewcode-find-source-info', find_example_source)
       app.connect('doctree-read', add_example_link)
       return {'parallel_read_safe': True}

To use non-importable source with Python object descriptions, also supply a
:class:`SourceLocation` through :event:`viewcode-resolve-source`, or disable
imported-member following when documented and source identities already match.
Non-Python providers can select a registered lexer using ``SourceInfo.lexer``.

.. _viewcode-source-menu:

Building a source menu
~~~~~~~~~~~~~~~~~~~~~~

If a document contains a source menu, it depends on the published modules
even when its own text is unchanged. For example, the following extension
rewrites a single menu page on every build, including builds targeting other
files. It queries viewcode when rendering the page, after publication has
been finalized.

.. code-block:: python

   from html import escape
   from sphinx.ext.viewcode import get_source_pages

   MENU = 'development/source_code'

   def rewrite_menu(app, env):
       return [MENU]

   def render_menu(app, pagename, templatename, context, doctree):
       if pagename != MENU:
           return
       for module, page in get_source_pages(app).items():
           uri = app.builder.get_relative_uri(pagename, page)
           context['body'] += f'<p><a href="{escape(uri)}">{escape(module)}</a></p>'

   def setup(app):
       app.setup_extension('sphinx.ext.viewcode')
       app.connect('env-updated', rewrite_menu)
       app.connect('html-page-context', render_menu)
