Utilities
=========

Sphinx provides utility classes and functions to develop extensions.


Base classes for components
---------------------------

These base classes are useful to allow your extensions to obtain Sphinx
components (e.g. :class:`.Config`, :class:`.BuildEnvironment` and so on) easily.

.. note:: The subclasses of them might not work with bare docutils because they
          are strongly coupled with Sphinx.

.. autoclass:: sphinx.transforms.SphinxTransform
   :members:

.. autoclass:: sphinx.transforms.post_transforms.SphinxPostTransform
   :members:

.. autoclass:: sphinx.util.docutils.SphinxDirective
   :members:

.. autoclass:: sphinx.util.docutils.SphinxRole
   :members:

.. autoclass:: sphinx.util.docutils.ReferenceRole
   :members:

.. autoclass:: sphinx.transforms.post_transforms.images.ImageConverter
   :members:


Utility functions
-----------------

.. autofunction:: sphinx.util.parsing.nested_parse_to_nodes


Utility types
-------------

.. autoclass:: sphinx.util.typing.ExtensionMetadata
   :members:


Python source analysis
----------------------

.. autoclass:: sphinx.pycode.ModuleAnalyzer

   .. automethod:: find_tags

   .. automethod:: find_definition

      .. versionadded:: 9.3

      Use ``accessor='getter'``, ``'setter'``, or ``'deleter'`` to select
      a property accessor. The analyzer considers all branches of a
      conditional without evaluating it. For example, if both branches
      define a getter, ``find_definition('C.x', accessor='getter')``
      returns ``None``. Pass ``first_line=C.x.fget.__code__.co_firstlineno``
      to select the active getter.

      For example, a property with a getter and a setter has two source ranges.

      .. code-block:: python

         from sphinx.pycode import ModuleAnalyzer

         source = """class C:
             @property
             def x(self): return self._x

             @x.setter
             def x(self, value): self._x = value
         """
         analyzer = ModuleAnalyzer.for_string(source, 'example')
         assert analyzer.find_definition('C.x', accessor='getter') == ('def', 2, 3)
         assert analyzer.find_definition('C.x', accessor='setter') == ('def', 5, 6)

      A line inside a recognized setter cannot select it as a getter.
      For a property built with ``property(func)``, the function has no
      accessor decorator. Supply a line in the function to identify it.
