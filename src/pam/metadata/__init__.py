"""Metadata extraction: external tools, the registry, and the base layer."""

from pam.metadata.extractors.exiftool import ExifToolError, ExifToolExtractor
from pam.metadata.extractors.ffprobe import FFprobeError, FFprobeExtractor
from pam.metadata.models import (
    ExtractorInfo,
    ExtractorReport,
    ExtractorStatus,
    ExtractionResult,
    FieldValue,
    classify_value,
    normalise_datetime,
)
from pam.metadata.registry import ExtractorRegistry, default_extractors
from pam.metadata.store import (
    MetadataStore,
    StoredField,
    store_extraction,
)

__all__ = [
    "ExifToolError",
    "ExifToolExtractor",
    "ExtractorInfo",
    "ExtractorRegistry",
    "ExtractorReport",
    "ExtractorStatus",
    "ExtractionResult",
    "FFprobeError",
    "FFprobeExtractor",
    "FieldValue",
    "MetadataStore",
    "StoredField",
    "classify_value",
    "default_extractors",
    "normalise_datetime",
    "store_extraction",
]
