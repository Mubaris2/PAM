"""Catalogue generation.

A catalogue is a *representation* of a part of the archive: the
metadata of the selected media, and a 128 pixel WebP thumbnail of each
one. It is deliberately not a copy of the originals — the portable
catalogue (Step 31) encrypts this representation so it can be carried
around, and it must never carry the full-resolution media with it.

The pieces are:

* :mod:`pam.catalogue.generator` — builds the catalogue and records the
  work as a job.
* :mod:`pam.ui.catalogue.panel` — the Catalogue section.
* :mod:`pam.ui.catalogue.filter_view` — the filter interface, which
  matches the Archive section.
"""

from pam.catalogue.generator import (
    CATALOGUE_FORMAT_VERSION,
    CatalogueGenerator,
    CatalogueItem,
    CatalogueReport,
    CatalogueResult,
    CatalogueStatus,
)

__all__ = [
    "CATALOGUE_FORMAT_VERSION",
    "CatalogueGenerator",
    "CatalogueItem",
    "CatalogueReport",
    "CatalogueResult",
    "CatalogueStatus",
]
