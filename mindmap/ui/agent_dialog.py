"""Set up an agent: the task, and optionally a folder it may read."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from ..models import COMPANIES, ModelSpec


class AgentDialog(QDialog):
    def __init__(self, task: str, spec: ModelSpec, parent=None, choose_folder=None):
        super().__init__(parent)
        self.setWindowTitle("Start an agent")
        self.resize(540, 380)
        self.spec = spec
        self.folder: str | None = None
        self.choose_folder = choose_folder or (
            lambda: QFileDialog.getExistingDirectory(self, "Folder the agent may read")
        )

        self.task = QPlainTextEdit(task)
        self.folder_label = QLabel()
        self.folder_label.setObjectName("subtle")
        pick = QPushButton("Choose folder…")
        pick.clicked.connect(self.pick_folder)
        self.clear_btn = QPushButton("No folder")
        self.clear_btn.clicked.connect(lambda: self.set_folder(None))
        row = QHBoxLayout()
        row.addWidget(self.folder_label, 1)
        row.addWidget(pick)
        row.addWidget(self.clear_btn)

        self.warning = QLabel()
        self.warning.setObjectName("status")
        self.warning.setWordWrap(True)
        how = QLabel(
            f"The agent ({spec.label}) splits the task into parts, works each one in its own "
            "branch, and writes a report here. It can only read the folder you choose, "
            "never change it."
        )
        how.setObjectName("subtle")
        how.setWordWrap(True)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.start_btn = buttons.button(QDialogButtonBox.Ok)
        self.start_btn.setText("Start agent")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.task.textChanged.connect(
            lambda: self.start_btn.setEnabled(bool(self.task.toPlainText().strip()))
        )

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Task"))
        layout.addWidget(self.task, 1)
        layout.addWidget(QLabel("Files"))
        layout.addLayout(row)
        layout.addWidget(self.warning)
        layout.addWidget(how)
        layout.addWidget(buttons)
        self.set_folder(None)

    def pick_folder(self) -> None:
        folder = self.choose_folder()
        if folder:
            self.set_folder(folder)

    def set_folder(self, folder: str | None) -> None:
        self.folder = folder
        self.folder_label.setText(folder or "No folder: the agent works from the chat only")
        self.clear_btn.setEnabled(folder is not None)
        if folder and not self.spec.is_local:
            self.warning.setText(
                f"Files the agent reads will be sent to {COMPANIES[self.spec.provider]}, "
                "because this chat uses a cloud model."
            )
        else:
            self.warning.setText("")

    def values(self) -> tuple[str, str | None]:
        return self.task.toPlainText().strip(), self.folder


def setup_agent(task: str, spec: ModelSpec, parent=None) -> tuple[str, str | None] | None:
    dialog = AgentDialog(task, spec, parent)
    return dialog.values() if dialog.exec() == QDialog.Accepted else None
