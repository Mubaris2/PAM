"""Step 15: automatic tag suggestions."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pam.media import MediaService
from pam.metadata import AnalyzerRegistry, TagCandidate
from pam.metadata.analyzers import (
    CameraAnalyzer,
    DateAnalyzer,
    FilenameAnalyzer,
    LocationAnalyzer,
    MediaTypeAnalyzer,
)
from pam.metadata.models import FieldValue, VALUE_TEXT
from pam.metadata.store import MetadataStore
from pam.tags import AssignmentType, SuggestionService, SuggestionStatus, TagRepository


@pytest.fixture
def tags(db) -> TagRepository:
    return TagRepository(db.connect())


@pytest.fixture
def service(db) -> SuggestionService:
    return SuggestionService(db.connect())


def make_media(db, name: str = "photo.jpg", source: str | None = None):
    digest = hashlib.sha256(name.encode()).hexdigest()
    path = source or f"/tmp/{name}"
    media, _ = MediaService(db.connect()).register_file(path, digest)
    return media


def store_field(db, media_id: str, name: str, value: str) -> None:
    from pam.media.models import MediaType
    from pam.metadata.models import ExtractionResult, ExtractorStatus

    MetadataStore(db.connect()).store_result(
        media_id,
        ExtractionResult(
            path=f"/tmp/{name}",
            extractor="exiftool",
            status=ExtractorStatus.OK,
            media_type=MediaType.IMAGE,
            fields=[FieldValue.from_raw(name, value, extractor="exiftool")],
        ),
    )


class TestDateAnalyzer:
    def test_the_year_is_suggested(self, db) -> None:
        media = make_media(db, "a.jpg")
        store_field(db, media.media_id, "EXIF:DateTimeOriginal", "2024:05:01 12:30:00")

        candidates = DateAnalyzer().analyze(media, {
            "EXIF:DateTimeOriginal": "2024:05:01 12:30:00"
        })

        assert "2024" in [c.name for c in candidates]

    def test_the_season_is_suggested(self, db) -> None:
        media = make_media(db, "b.jpg")
        candidates = DateAnalyzer().analyze(media, {
            "EXIF:DateTimeOriginal": "2024:05:01 12:30:00"
        })

        assert "spring" in [c.name for c in candidates]

    def test_winter_covers_december_january_february(self, db) -> None:
        media = make_media(db, "c.jpg")
        for raw, expected in (
            ("2024:12:15 10:00:00", "winter"),
            ("2024:01:15 10:00:00", "winter"),
            ("2024:02:15 10:00:00", "winter"),
        ):
            candidates = DateAnalyzer().analyze(media, {
                "EXIF:DateTimeOriginal": raw
            })
            assert expected in [c.name for c in candidates]

    def test_an_unparseable_date_suggests_nothing(self, db) -> None:
        media = make_media(db, "d.jpg")
        candidates = DateAnalyzer().analyze(media, {
            "EXIF:DateTimeOriginal": "not a date at all"
        })
        assert candidates == []

    def test_a_missing_date_suggests_nothing(self, db) -> None:
        media = make_media(db, "e.jpg")
        assert DateAnalyzer().analyze(media, {}) == []

    def test_a_correction_is_used_over_the_extracted_value(self, db) -> None:
        from pam.metadata.overrides import OverrideStore

        media = make_media(db, "f.jpg")
        store_field(db, media.media_id, "EXIF:DateTimeOriginal", "1999:05:01 12:30:00")
        OverrideStore(db.connect()).set_override(
            media.media_id, "EXIF:DateTimeOriginal", "2024-05-01T12:30:00Z"
        )

        service = SuggestionService(db.connect())
        names = [c.name for c in service.candidates(media.media_id)]
        assert "2024" in names
        assert "1999" not in names


class TestLocationAnalyzer:
    def test_a_city_is_suggested(self, db) -> None:
        media = make_media(db, "g.jpg")
        candidates = LocationAnalyzer().analyze(media, {
            "Composite:City": "Mumbai"
        })
        assert "Mumbai" in [c.name for c in candidates]

    def test_a_country_is_suggested(self, db) -> None:
        media = make_media(db, "h.jpg")
        candidates = LocationAnalyzer().analyze(media, {
            "Composite:Country": "India"
        })
        assert "India" in [c.name for c in candidates]

    def test_gps_coordinates_suggest_geotagged(self, db) -> None:
        media = make_media(db, "i.jpg")
        candidates = LocationAnalyzer().analyze(media, {
            "Composite:GPSLatitude": "19.07"
        })
        assert "geotagged" in [c.name for c in candidates]

    def test_a_comma_separated_place_is_split(self, db) -> None:
        media = make_media(db, "j.jpg")
        candidates = LocationAnalyzer().analyze(media, {
            "Composite:City": "Mumbai, India"
        })
        assert "Mumbai" in [c.name for c in candidates]
        assert "Mumbai, India" not in [c.name for c in candidates]

    def test_no_location_suggests_nothing(self, db) -> None:
        media = make_media(db, "k.jpg")
        assert LocationAnalyzer().analyze(media, {}) == []


class TestMediaTypeAnalyzer:
    def test_an_image_is_suggested_as_a_photo(self, db) -> None:
        media = make_media(db, "photo.jpg")
        candidates = MediaTypeAnalyzer().analyze(media, {})
        assert "photo" in [c.name for c in candidates]

    def test_a_video_is_suggested_as_a_video(self, db) -> None:
        media = make_media(db, "clip.mp4")
        candidates = MediaTypeAnalyzer().analyze(media, {})
        assert "video" in [c.name for c in candidates]


class TestCameraAnalyzer:
    def test_the_camera_model_is_suggested(self, db) -> None:
        media = make_media(db, "l.jpg")
        candidates = CameraAnalyzer().analyze(media, {
            "EXIF:Model": "Canon EOS R6"
        })
        assert "Canon EOS R6" in [c.name for c in candidates]

    def test_the_maker_is_added_when_it_is_not_already_there(self, db) -> None:
        media = make_media(db, "m.jpg")
        candidates = CameraAnalyzer().analyze(media, {
            "EXIF:Make": "Canon",
            "EXIF:Model": "EOS R6",
        })
        assert "Canon EOS R6" in [c.name for c in candidates]

    def test_a_model_that_already_names_the_maker_is_not_doubled(
        self, db
    ) -> None:
        media = make_media(db, "n.jpg")
        candidates = CameraAnalyzer().analyze(media, {
            "EXIF:Make": "Canon",
            "EXIF:Model": "Canon EOS R6",
        })
        assert "Canon Canon EOS R6" not in [c.name for c in candidates]

    def test_no_camera_suggests_nothing(self, db) -> None:
        media = make_media(db, "o.jpg")
        assert CameraAnalyzer().analyze(media, {}) == []


class TestFilenameAnalyzer:
    def test_the_folder_is_suggested(self, db) -> None:
        media = make_media(db, "p.jpg", source="/photos/Holiday/p.jpg")
        candidates = FilenameAnalyzer().analyze(media, {})
        assert "Holiday" in [c.name for c in candidates]

    def test_the_filename_itself_is_not_suggested(self, db) -> None:
        media = make_media(db, "IMG_1234.jpg", source="/photos/Holiday/IMG_1234.jpg")
        candidates = FilenameAnalyzer().analyze(media, {})
        assert "IMG_1234" not in [c.name for c in candidates]


class TestRegistry:
    def test_duplicate_names_are_collapsed(self) -> None:
        registry = AnalyzerRegistry.default()
        media = None

        class Fixed:
            def analyze(self, media, fields):
                return [TagCandidate(name="2024", source="date", confidence=0.9)]

        class Other:
            def analyze(self, media, fields):
                return [TagCandidate(name="2024", source="filename", confidence=0.5)]

        registry.analyzers = [Fixed(), Other()]
        candidates = registry.analyze(media, {})
        assert len(candidates) == 1
        assert candidates[0].confidence == 0.9

    def test_the_more_confident_reason_wins(self) -> None:
        registry = AnalyzerRegistry.default()

        class Low:
            def analyze(self, media, fields):
                return [TagCandidate(name="x", source="filename", confidence=0.2)]

        class High:
            def analyze(self, media, fields):
                return [TagCandidate(name="x", source="date", confidence=0.9)]

        registry.analyzers = [Low(), High()]
        candidates = registry.analyze(None, {})
        assert candidates[0].source == "date"


class TestReview:
    def test_suggestions_are_proposed_not_applied(
        self, db, service: SuggestionService
    ) -> None:
        media = make_media(db, "q.jpg")
        store_field(db, media.media_id, "EXIF:DateTimeOriginal", "2024:05:01 12:30:00")

        review = service.suggest(media.media_id)

        assert review.pending
        # Nothing has been assigned yet.
        assert TagRepository(db.connect()).tags_for_media(media.media_id) == []

    def test_a_suggestion_can_be_accepted(
        self, db, service: SuggestionService
    ) -> None:
        media = make_media(db, "r.jpg")
        store_field(db, media.media_id, "EXIF:DateTimeOriginal", "2024:05:01 12:30:00")

        review = service.suggest(media.media_id)
        service.accept(review, "2024")

        assert review.by_name("2024").status is SuggestionStatus.ACCEPTED

    def test_a_suggestion_can_be_rejected(
        self, db, service: SuggestionService
    ) -> None:
        media = make_media(db, "s.jpg")
        store_field(db, media.media_id, "EXIF:DateTimeOriginal", "2024:05:01 12:30:00")

        review = service.suggest(media.media_id)
        service.reject(review, "2024")

        assert review.by_name("2024").status is SuggestionStatus.REJECTED

    def test_a_suggestion_can_be_modified(
        self, db, service: SuggestionService
    ) -> None:
        media = make_media(db, "t.jpg")
        store_field(db, media.media_id, "EXIF:DateTimeOriginal", "2024:05:01 12:30:00")

        review = service.suggest(media.media_id)
        service.modify(review, "2024", "Summer 2024")

        suggestion = review.by_name("2024")
        assert suggestion.status is SuggestionStatus.MODIFIED
        assert suggestion.effective_name == "Summer 2024"

    def test_an_already_applied_tag_is_not_offered_again(
        self, db, service: SuggestionService, tags: TagRepository
    ) -> None:
        media = make_media(db, "u.jpg")
        store_field(db, media.media_id, "EXIF:DateTimeOriginal", "2024:05:01 12:30:00")
        tag = tags.create("2024")
        tags.assign(media.media_id, tag.tag_id)

        review = service.suggest(media.media_id)
        assert review.by_name("2024").status is SuggestionStatus.ALREADY_ASSIGNED

    def test_a_suggestion_carries_its_reason(
        self, db, service: SuggestionService
    ) -> None:
        media = make_media(db, "v.jpg")
        store_field(db, media.media_id, "EXIF:DateTimeOriginal", "2024:05:01 12:30:00")

        review = service.suggest(media.media_id)
        assert "2024" in review.by_name("2024").reason

    def test_many_items_can_be_suggested(
        self, db, service: SuggestionService
    ) -> None:
        media = make_media(db, "w.jpg")
        reviews = service.suggest_many([media.media_id])
        assert len(reviews) == 1


class TestApplying:
    def test_an_accepted_suggestion_becomes_an_assignment(
        self, db, service: SuggestionService, tags: TagRepository
    ) -> None:
        media = make_media(db, "x.jpg")
        store_field(db, media.media_id, "EXIF:DateTimeOriginal", "2024:05:01 12:30:00")

        review = service.suggest(media.media_id)
        service.accept(review, "2024")
        applied = service.apply(review)

        assert [t.name for t in applied] == ["2024"]
        assert "2024" in [t.name for t in tags.tags_for_media(media.media_id)]

    def test_a_rejected_suggestion_is_not_applied(
        self, db, service: SuggestionService, tags: TagRepository
    ) -> None:
        media = make_media(db, "y.jpg")
        store_field(db, media.media_id, "EXIF:DateTimeOriginal", "2024:05:01 12:30:00")

        review = service.suggest(media.media_id)
        service.reject(review, "2024")
        service.apply(review)

        assert tags.tags_for_media(media.media_id) == []

    def test_a_pending_suggestion_is_not_applied(
        self, db, service: SuggestionService, tags: TagRepository
    ) -> None:
        media = make_media(db, "z.jpg")
        store_field(db, media.media_id, "EXIF:DateTimeOriginal", "2024:05:01 12:30:00")

        review = service.suggest(media.media_id)
        service.apply(review)

        assert tags.tags_for_media(media.media_id) == []

    def test_a_modified_suggestion_is_applied_with_the_new_name(
        self, db, service: SuggestionService, tags: TagRepository
    ) -> None:
        media = make_media(db, "aa.jpg")
        store_field(db, media.media_id, "EXIF:DateTimeOriginal", "2024:05:01 12:30:00")

        review = service.suggest(media.media_id)
        service.modify(review, "2024", "Summer 2024")
        service.apply(review)

        names = [t.name for t in tags.tags_for_media(media.media_id)]
        assert "Summer 2024" in names
        assert "2024" not in names

    def test_an_applied_suggestion_is_marked_automatic(
        self, db, service: SuggestionService, tags: TagRepository
    ) -> None:
        media = make_media(db, "bb.jpg")
        store_field(db, media.media_id, "EXIF:DateTimeOriginal", "2024:05:01 12:30:00")

        review = service.suggest(media.media_id)
        service.accept(review, "2024")
        service.apply(review)

        assignments = tags.assignments_for_media(media.media_id)
        assert assignments[0].assignment_type is AssignmentType.AUTOMATIC

    def test_accept_all_accepts_the_pending_ones(
        self, db, service: SuggestionService
    ) -> None:
        media = make_media(db, "cc.jpg")
        store_field(db, media.media_id, "EXIF:DateTimeOriginal", "2024:05:01 12:30:00")

        review = service.suggest(media.media_id)
        accepted = service.accept_all(review)

        assert accepted == len(review.suggestions)
        assert not review.pending

    def test_reject_all_rejects_the_pending_ones(
        self, db, service: SuggestionService
    ) -> None:
        media = make_media(db, "dd.jpg")
        store_field(db, media.media_id, "EXIF:DateTimeOriginal", "2024:05:01 12:30:00")

        review = service.suggest(media.media_id)
        rejected = service.reject_all(review)

        assert rejected == len(review.suggestions)
        assert not review.pending

    def test_the_whole_flow_can_run_in_one_call(
        self, db, service: SuggestionService, tags: TagRepository
    ) -> None:
        media = make_media(db, "ee.jpg")
        store_field(db, media.media_id, "EXIF:DateTimeOriginal", "2024:05:01 12:30:00")
        store_field(db, media.media_id, "Composite:City", "Mumbai")

        review = service.apply_decision(
            media.media_id,
            accepted=["2024", "Mumbai"],
            rejected=["photo"],
            modified={"spring": "Spring 2024"},
        )

        names = {t.name for t in tags.tags_for_media(media.media_id)}
        assert "2024" in names
        assert "Spring 2024" in names
        assert "spring" not in names
        assert "Mumbai" in names
        assert "photo" not in names

    def test_an_unknown_suggestion_name_is_an_error(
        self, db, service: SuggestionService
    ) -> None:
        media = make_media(db, "ff.jpg")
        review = service.suggest(media.media_id)
        with pytest.raises(KeyError):
            service.accept(review, "does-not-exist")

    def test_applying_nothing_does_nothing(
        self, db, service: SuggestionService, tags: TagRepository
    ) -> None:
        media = make_media(db, "gg.jpg")
        review = service.suggest(media.media_id)
        assert service.apply(review) == []
        assert tags.tags_for_media(media.media_id) == []
