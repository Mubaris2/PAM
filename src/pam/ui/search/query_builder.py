"""The query builder: the widgets that make up an advanced query.

The builder is deliberately made of *simple rows* rather than a free-text
query language. A person who has never seen PAM should be able to say
"tags, date between these two, resolution at least that" by filling in
boxes, and should be able to see what they built as a sentence before
running it.

The rows are:

* **A tag condition**, built from the same expression language the tag
  groups use (Step 17). The builder can produce the four shapes a
  person actually wants: *all of these tags*, *any of these tags*, *not
  this tag*, and *all of these except that one*.
* **Range rows**, one per kind of range: date, file size, resolution,
  duration. Each row has a minimum and a maximum; leaving one blank
  means "no limit on that side".

Everything is combined with AND. The boolean freedom is in the tag
condition, and having two places to express it would only make the
results harder to predict.

The builder also carries the **saved queries**: a list the user can
save the current query to and reload from.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from pam.search.advanced import (
    AdvancedQuery,
    RangeCriterion,
    RangeKind,
    SavedSearch,
    SavedSearchService,
)
from pam.tags.expressions import TagExpression
from pam.tags.repository import TagRepository

logger = logging.getLogger(__name__)


class TagConditionMode(str, enum.Enum):
    """The shapes of tag condition the builder offers."""

    #: Every one of the listed tags.
    ALL = "all"

    #: At least one of the listed tags.
    ANY = "any"

    #: None of the listed tags.
    NONE = "none"

    #: Every listed tag except the last one.
    ALL_EXCEPT = "all_except"

    @property
    def label(self) -> str:
        return {
            TagConditionMode.ALL: "All of these tags",
            TagConditionMode.ANY: "Any of these tags",
            TagConditionMode.NONE: "None of these tags",
            TagConditionMode.ALL_EXCEPT: "All of these except the last",
        }[self]


@dataclass
class TagCondition:
    """What the user asked for in the tag row."""

    mode: TagConditionMode = TagConditionMode.ALL
    #: The tag names, in the order the user typed them.
    names: list[str] = None  # type: ignore[assignment]
    #: The repository the names are resolved against. None means the
    #: names cannot be resolved, so the condition asks for nothing.
    repository: TagRepository | None = None

    def __post_init__(self) -> None:
        if self.names is None:
            self.names = []

    @property
    def is_empty(self) -> bool:
        return not [name for name in self.names if name.strip()]

    def to_expression(self) -> TagExpression | None:
        """The expression this condition means.

        None when the condition asks for nothing, so the caller can
        leave the tag part of the query out entirely.
        """
        names = [name.strip() for name in self.names if name and name.strip()]
        if not names:
            return None

        if self.mode is TagConditionMode.NONE:
            # "None of these" is the complement of "any of these".
            ids = self._tag_ids(names)
            if not ids:
                return None
            return TagExpression.not_(TagExpression.any_of(ids))

        if self.mode is TagConditionMode.ALL_EXCEPT:
            if len(names) < 2:
                return None
            included = self._tag_ids(names[:-1])
            excluded = self._tag_ids(names[-1:])
            if not included or not excluded:
                return None
            return TagExpression.and_(
                TagExpression.all_of(included),
                TagExpression.not_(TagExpression.tag(excluded[0])),
            )

        if self.mode is TagConditionMode.ANY:
            ids = self._tag_ids(names)
            if not ids:
                return None
            return TagExpression.any_of(ids)

        ids = self._tag_ids(names)
        if not ids:
            return None
        return TagExpression.all_of(ids)

    def _tag_ids(self, names: list[str]) -> list[str]:
        """Resolve names to ids, dropping the ones that do not exist."""
        if self.repository is None:
            return []
        ids: list[str] = []
        for name in names:
            tag = self.repository.get_by_name(name)
            if tag is not None and tag.tag_id not in ids:
                ids.append(tag.tag_id)
        return ids


class TagConditionRow(QWidget):
    """The row that builds the tag condition."""

    changed = Signal()

    def __init__(self, repository: TagRepository | None = None, parent=None):
        super().__init__(parent)
        self._repository = repository

        self.mode_combo = QComboBox()
        self.mode_combo.setObjectName("tag-condition-mode")
        for mode in TagConditionMode:
            self.mode_combo.addItem(mode.label, mode.value)
        self.mode_combo.currentIndexChanged.connect(lambda _index: self.changed.emit())

        self.tags_edit = QLineEdit()
        self.tags_edit.setObjectName("tag-condition-tags")
        self.tags_edit.setPlaceholderText("Tag names, separated by commas")
        self.tags_edit.textChanged.connect(lambda _text: self.changed.emit())

        self.hint = QLabel("")
        self.hint.setObjectName("tag-condition-hint")
        self.hint.setWordWrap(True)

        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(self.mode_combo)
        row.addWidget(self.tags_edit, 1)
        layout.addLayout(row)
        layout.addWidget(self.hint)
        self.setObjectName("tag-condition-row")

    def condition(self) -> TagCondition:
        """What the row currently says."""
        names = [
            part.strip()
            for part in self.tags_edit.text().split(",")
            if part.strip()
        ]
        return TagCondition(
            mode=TagConditionMode(self.mode_combo.currentData()),
            names=names,
            repository=self._repository,
        )

    def set_condition(self, condition: TagCondition) -> None:
        """Show a condition in the row."""
        index = self.mode_combo.findData(condition.mode.value)
        if index >= 0:
            self.mode_combo.setCurrentIndex(index)
        self.tags_edit.setText(", ".join(condition.names))

class RangeRow(QWidget):
    """One range: a minimum, a maximum, and a unit.

    Each bound has a checkbox beside it. An unchecked bound means "no
    limit on that side", which is different from a bound of zero — and
    a spin box whose zero means "any" cannot express "at most zero",
    which is a real bound for a file size.
    """

    changed = Signal()

    def __init__(self, kind: RangeKind, parent=None):
        super().__init__(parent)
        self.kind = kind

        self.use_minimum = QCheckBox()
        self.use_minimum.setObjectName(f"range-{kind.value}-use-min")
        self.use_minimum.toggled.connect(lambda _checked: self.changed.emit())

        self.minimum = QDoubleSpinBox()
        self.minimum.setObjectName(f"range-{kind.value}-min")
        self.minimum.setRange(0, 2**53)
        self.minimum.setDecimals(0)
        self.minimum.setEnabled(False)
        self.minimum.valueChanged.connect(lambda _value: self.changed.emit())

        self.use_maximum = QCheckBox()
        self.use_maximum.setObjectName(f"range-{kind.value}-use-max")
        self.use_maximum.toggled.connect(lambda _checked: self.changed.emit())

        self.maximum = QDoubleSpinBox()
        self.maximum.setObjectName(f"range-{kind.value}-max")
        self.maximum.setRange(0, 2**53)
        self.maximum.setDecimals(0)
        self.maximum.setEnabled(False)
        self.maximum.valueChanged.connect(lambda _value: self.changed.emit())

        self.field_combo = QComboBox()
        self.field_combo.setObjectName(f"range-{kind.value}-field")
        self.field_combo.setVisible(False)
        self.field_combo.currentIndexChanged.connect(lambda _index: self.changed.emit())

        self._row = QHBoxLayout()
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.addWidget(QLabel("from"))
        self._row.addWidget(self.use_minimum)
        self._row.addWidget(self.minimum)
        self._row.addWidget(QLabel("to"))
        self._row.addWidget(self.use_maximum)
        self._row.addWidget(self.maximum)
        self._row.addWidget(QLabel(self.kind.unit))
        self._row.addWidget(self.field_combo)
        self._row.addStretch(1)
        self.setLayout(self._row)
        self.setObjectName(f"range-row-{kind.value}")

    def criterion(self) -> RangeCriterion:
        """What the row currently says.

        A bound whose checkbox is off is not a bound at all, so the
        criterion omits it rather than asking for zero.
        """
        minimum = self.minimum.value() if self.use_minimum.isChecked() else None
        maximum = self.maximum.value() if self.use_maximum.isChecked() else None
        field_name = self.field_combo.currentText() if self.field_combo.isVisible() else ""

        if self.kind is RangeKind.DATE:
            return RangeCriterion.date(
                minimum=minimum, maximum=maximum, field_name=field_name
            )
        if self.kind is RangeKind.SIZE:
            return RangeCriterion.size(minimum=minimum, maximum=maximum)
        if self.kind is RangeKind.RESOLUTION:
            return RangeCriterion.resolution(minimum=minimum, maximum=maximum)
        return RangeCriterion.duration(minimum=minimum, maximum=maximum)

    def set_criterion(self, criterion: RangeCriterion) -> None:
        """Show a criterion in the row."""
        if criterion.kind is RangeKind.DATE:
            if criterion.minimum:
                self.minimum.setValue(_to_float(criterion.minimum))
                self.use_minimum.setChecked(True)
            if criterion.maximum:
                self.maximum.setValue(_to_float(criterion.maximum))
                self.use_maximum.setChecked(True)
            if criterion.field_name:
                index = self.field_combo.findText(criterion.field_name)
                if index >= 0:
                    self.field_combo.setCurrentIndex(index)
            return

        low, high = criterion.numeric_bounds()
        if low is not None:
            self.minimum.setValue(low)
            self.use_minimum.setChecked(True)
        if high is not None:
            self.maximum.setValue(high)
            self.use_maximum.setChecked(True)


class DateRangeRow(RangeRow):
    """A date range, using date editors rather than numbers.

    Dates are the one range where a number box would be wrong: the user
    thinks in calendar dates, not in seconds since the epoch.
    """

    def __init__(self, parent=None):
        # The base class builds the number-spinner layout, which is
        # replaced below with date editors.
        super().__init__(RangeKind.DATE, parent)

        self.minimum = QDateEdit()
        self.minimum.setObjectName("range-date-min")
        self.minimum.setCalendarPopup(True)
        self.minimum.setDisplayFormat("yyyy-MM-dd")
        self.minimum.dateChanged.connect(lambda _date: self.changed.emit())

        self.maximum = QDateEdit()
        self.maximum.setObjectName("range-date-max")
        self.maximum.setCalendarPopup(True)
        self.maximum.setDisplayFormat("yyyy-MM-dd")
        self.maximum.dateChanged.connect(lambda _date: self.changed.emit())

        # Replace the base class's layout rather than adding a second one.
        old_layout = self.layout()
        self.setLayout(None)
        while old_layout.count():
            item = old_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        old_layout.deleteLater()

        self._row = QHBoxLayout()
        self._row.setContentsMargins(0, 0, 0, 0)
        self._row.addWidget(QLabel("from"))
        self._row.addWidget(self.use_minimum)
        self._row.addWidget(self.minimum)
        self._row.addWidget(QLabel("to"))
        self._row.addWidget(self.use_maximum)
        self._row.addWidget(self.maximum)
        self._row.addStretch(1)
        self.setLayout(self._row)

    def criterion(self) -> RangeCriterion:
        field_name = self.field_combo.currentText() if self.field_combo.isVisible() else ""
        minimum = (
            self.minimum.date().toString("yyyy-MM-dd")
            if self.use_minimum.isChecked()
            else None
        )
        maximum = (
            self.maximum.date().toString("yyyy-MM-dd")
            if self.use_maximum.isChecked()
            else None
        )
        return RangeCriterion.date(minimum=minimum, maximum=maximum, field_name=field_name)

    def set_criterion(self, criterion: RangeCriterion) -> None:
        from PySide6.QtCore import QDate

        if criterion.minimum:
            self.minimum.setDate(QDate.fromString(str(criterion.minimum)[:10], "yyyy-MM-dd"))
            self.use_minimum.setChecked(True)
        if criterion.maximum:
            self.maximum.setDate(QDate.fromString(str(criterion.maximum)[:10], "yyyy-MM-dd"))
            self.use_maximum.setChecked(True)
        if criterion.field_name:
            index = self.field_combo.findText(criterion.field_name)
            if index >= 0:
                self.field_combo.setCurrentIndex(index)


class QueryBuilder(QWidget):
    """The whole builder: a tag row, four range rows, and saved queries.

    The builder does not run anything. It produces an
    :class:`AdvancedQuery` and says so; the panel runs it.
    """

    #: Emitted whenever the query changes.
    queryChanged = Signal()

    def __init__(
        self,
        connection=None,
        repository: TagRepository | None = None,
        saved_searches: SavedSearchService | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.connection = connection
        self._repository = repository or (
            TagRepository(connection) if connection is not None else None
        )
        self.saved = saved_searches or (
            SavedSearchService(connection) if connection is not None else None
        )

        self._build()

    def _build(self) -> None:
        self.tag_row = TagConditionRow(self._repository)
        self.tag_row.changed.connect(self._on_changed)

        self.type_combo = QComboBox()
        self.type_combo.setObjectName("query-media-type")
        self.type_combo.addItem("Images", "image")
        self.type_combo.addItem("Videos", "video")
        self.type_combo.addItem("Images and videos", "")
        self.type_combo.currentIndexChanged.connect(self._on_changed)

        self.date_row = DateRangeRow()
        self.size_row = RangeRow(RangeKind.SIZE)
        self.resolution_row = RangeRow(RangeKind.RESOLUTION)
        self.duration_row = RangeRow(RangeKind.DURATION)

        for row in (self.date_row, self.size_row, self.resolution_row, self.duration_row):
            row.changed.connect(self._on_changed)

        self.type_group = QGroupBox("What to look at")
        type_layout = QFormLayout(self.type_group)
        type_layout.addRow("Media type", self.type_combo)

        self.tag_group = QGroupBox("Tags")
        tag_layout = QVBoxLayout(self.tag_group)
        tag_layout.addWidget(self.tag_row)

        self.ranges_group = QGroupBox("Ranges")
        ranges_layout = QFormLayout(self.ranges_group)
        ranges_layout.addRow("Date", self.date_row)
        ranges_layout.addRow("File size", self.size_row)
        ranges_layout.addRow("Resolution", self.resolution_row)
        ranges_layout.addRow("Duration", self.duration_row)

        self.saved_list = QListWidget()
        self.saved_list.setObjectName("saved-searches")
        self.saved_list.itemSelectionChanged.connect(self._on_saved_selected)

        self.save_button = QPushButton("Save query…")
        self.save_button.setObjectName("save-query")
        self.save_button.clicked.connect(self._on_save_clicked)

        self.load_button = QPushButton("Load")
        self.load_button.setObjectName("load-query")
        self.load_button.clicked.connect(self._on_load_clicked)

        self.delete_button = QPushButton("Delete")
        self.delete_button.setObjectName("delete-query")
        self.delete_button.clicked.connect(self._on_delete_clicked)

        saved_buttons = QHBoxLayout()
        saved_buttons.addWidget(self.load_button)
        saved_buttons.addWidget(self.delete_button)
        saved_buttons.addStretch(1)

        self.saved_group = QGroupBox("Saved queries")
        saved_layout = QVBoxLayout(self.saved_group)
        saved_layout.addWidget(self.saved_list)
        saved_layout.addWidget(self.save_button)
        saved_layout.addLayout(saved_buttons)

        layout = QVBoxLayout(self)
        layout.addWidget(self.type_group)
        layout.addWidget(self.tag_group)
        layout.addWidget(self.ranges_group)
        layout.addWidget(self.saved_group)
        layout.addStretch(1)
        self.setObjectName("query-builder")

        self.refresh_saved()

    # -- the query ---------------------------------------------------------

    def query(self) -> AdvancedQuery:
        """The query the builder currently describes."""
        media_type = self.type_combo.currentData()
        media_types = (media_type,) if media_type else ()

        condition = self.tag_row.condition()
        expression = condition.to_expression()

        ranges = [
            self.date_row.criterion(),
            self.size_row.criterion(),
            self.resolution_row.criterion(),
            self.duration_row.criterion(),
        ]

        return AdvancedQuery(
            tag_expression=expression,
            ranges=ranges,
            media_types=media_types,
        )

    def set_query(self, query: AdvancedQuery) -> None:
        """Show a query in the builder."""
        if query.media_types:
            index = self.type_combo.findData(query.media_types[0])
            if index >= 0:
                self.type_combo.setCurrentIndex(index)
        else:
            index = self.type_combo.findData("")
            if index >= 0:
                self.type_combo.setCurrentIndex(index)

        if query.tag_expression is not None:
            names = self._names_for(query.tag_expression)
            mode = TagConditionMode.ALL
            if query.tag_expression.operator.value == "or":
                mode = TagConditionMode.ANY
            self.tag_row.set_condition(
                TagCondition(mode=mode, names=names, repository=self._repository)
            )
        else:
            self.tag_row.set_condition(
                TagCondition(repository=self._repository)
            )

        by_kind = {criterion.kind: criterion for criterion in query.ranges}
        if RangeKind.DATE in by_kind:
            self.date_row.set_criterion(by_kind[RangeKind.DATE])
        if RangeKind.SIZE in by_kind:
            self.size_row.set_criterion(by_kind[RangeKind.SIZE])
        if RangeKind.RESOLUTION in by_kind:
            self.resolution_row.set_criterion(by_kind[RangeKind.RESOLUTION])
        if RangeKind.DURATION in by_kind:
            self.duration_row.set_criterion(by_kind[RangeKind.DURATION])

    def _names_for(self, expression: TagExpression) -> list[str]:
        """The tag names an expression refers to."""
        if self._repository is None:
            return []
        names: list[str] = []
        for tag_id in expression.tag_ids:
            tag = self._repository.get_by_id(tag_id)
            if tag is not None:
                names.append(tag.name)
        return names

    # -- the saved queries -------------------------------------------------

    def refresh_saved(self) -> None:
        """Reload the list of saved queries."""
        self.saved_list.clear()
        if self.saved is None:
            return
        for saved in self.saved.list():
            item = QListWidgetItem(saved.name)
            item.setData(_SAVED_ID_ROLE, saved.saved_search_id)
            self.saved_list.addItem(item)

    def _on_save_clicked(self) -> None:
        """Ask for a name and save the current query."""
        from PySide6.QtWidgets import QInputDialog

        if self.saved is None:
            return

        name, accepted = QInputDialog.getText(
            self, "Save query", "Name for this query:"
        )
        if not accepted or not name.strip():
            return

        try:
            self.saved.save(name, self.query())
        except Exception:  # noqa: BLE001 - a bad name must not crash the panel
            logger.exception("Could not save the query")
            return
        self.refresh_saved()

    def _on_load_clicked(self) -> None:
        """Load the selected saved query into the builder."""
        saved = self.selected_saved()
        if saved is None:
            return
        self.set_query(saved.query)

    def _on_delete_clicked(self) -> None:
        """Forget the selected saved query."""
        saved = self.selected_saved()
        if saved is None or self.saved is None:
            return
        self.saved.delete(saved.saved_search_id)
        self.refresh_saved()

    def _on_saved_selected(self) -> None:
        """A saved query was picked: show what it means."""
        saved = self.selected_saved()
        if saved is None:
            return
        names = self._names()
        self.saved_list.setToolTip(saved.describe(names))

    def selected_saved(self) -> SavedSearch | None:
        """The saved query the user picked, if any."""
        item = self.saved_list.currentItem()
        if item is None:
            return None
        saved_search_id = item.data(_SAVED_ID_ROLE)
        if self.saved is None or not saved_search_id:
            return None
        return self.saved.get(saved_search_id)

    def _names(self) -> dict[str, str]:
        if self._repository is None:
            return {}
        return {tag.tag_id: tag.name for tag in self._repository.list_all()}

    # -- signals -----------------------------------------------------------

    def _on_changed(self) -> None:
        self.queryChanged.emit()


#: The Qt role the saved search id is kept in.
_SAVED_ID_ROLE = 1000 + 1


def _to_float(value: object) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
