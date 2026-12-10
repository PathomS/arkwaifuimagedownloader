"""Modern Windows desktop interface for the Arkwaifu chapter downloader."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QCloseEvent, QFont
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QDoubleSpinBox,
    QVBoxLayout,
    QWidget,
)


def configure_bundled_browser() -> None:
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(base / "ms-playwright")


configure_bundled_browser()


class QtLogHandler(logging.Handler):
    def __init__(self, emit_log) -> None:
        super().__init__()
        self.emit_log = emit_log
        self.setFormatter(logging.Formatter("%(asctime)s  %(levelname)s  %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.emit_log(self.format(record))
        except Exception:
            self.handleError(record)


class CrawlWorker(QThread):
    log_line = Signal(str)
    result = Signal(str)
    failed = Signal(str)

    def __init__(self, args: SimpleNamespace, output: Path) -> None:
        super().__init__()
        self.args = args
        self.output = output

    def run(self) -> None:
        from main import execute

        root_logger = logging.getLogger()
        root_logger.handlers.clear()
        root_logger.setLevel(logging.INFO)
        file_handler = logging.FileHandler(self.output / "crawler.log", encoding="utf-8")
        file_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        root_logger.addHandler(file_handler)
        root_logger.addHandler(QtLogHandler(self.log_line.emit))
        logging.getLogger("httpx").setLevel(logging.WARNING)
        try:
            asyncio.run(execute(self.args))
            self.result.emit("Finished")
        except Exception as exc:
            logging.exception("Desktop run failed")
            self.failed.emit(str(exc))
        finally:
            for handler in list(root_logger.handlers):
                handler.flush()
                handler.close()
                root_logger.removeHandler(handler)


class DownloaderApp(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.worker: CrawlWorker | None = None
        self.setWindowTitle("Arkwaifu Archive Downloader")
        self.setMinimumSize(850, 650)
        self.resize(960, 760)
        self.setStyleSheet(self._stylesheet())
        self._build_ui()

    def _stylesheet(self) -> str:
        return """
        QWidget { background: #0b1018; color: #e8edf5; font-family: "Segoe UI"; font-size: 10pt; }
        QLabel#title { font-size: 23pt; font-weight: 700; color: #f5f8fc; }
        QLabel#subtitle { color: #91a0b4; font-size: 10pt; }
        QLabel.fieldLabel { color: #bdc8d7; font-weight: 600; }
        QLabel#status { color: #96a6ba; }
        QFrame#card { background: #111a27; border: 1px solid #1f2b3b; border-radius: 12px; }
        QLineEdit, QSpinBox, QDoubleSpinBox {
            background: #0c131e; border: 1px solid #27374a; border-radius: 7px;
            padding: 9px 10px; color: #edf3fa; selection-background-color: #3478db;
        }
        QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus { border: 1px solid #4388ec; }
        QSpinBox, QDoubleSpinBox { min-height: 20px; }
        QPushButton {
            background: #1b2737; border: 1px solid #2a3a4e; border-radius: 7px;
            color: #e4ebf4; padding: 9px 14px; font-weight: 600;
        }
        QPushButton:hover { background: #26374c; border-color: #3b526d; }
        QPushButton:pressed { background: #162131; }
        QPushButton:disabled { color: #69788b; background: #141c27; border-color: #222e3d; }
        QPushButton#primary { color: white; background: #2878e5; border: 1px solid #3987f1; }
        QPushButton#primary:hover { background: #3888f5; }
        QPushButton#browse { padding-left: 13px; padding-right: 13px; }
        QPlainTextEdit {
            background: #080d14; border: 1px solid #202c3b; border-radius: 8px;
            color: #c9d5e4; padding: 9px; font-family: "Cascadia Code", "Consolas"; font-size: 9pt;
        }
        QProgressBar { background: #141e2b; border: none; border-radius: 3px; max-height: 6px; }
        QProgressBar::chunk { background: #3987f1; border-radius: 3px; }
        QToolTip { background: #172334; color: #edf3fa; border: 1px solid #34465b; padding: 5px; }
        """

    def _build_ui(self) -> None:
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.setContentsMargins(28, 22, 28, 20)
        layout.setSpacing(15)

        title = QLabel("Arkwaifu Archive Downloader")
        title.setObjectName("title")
        subtitle = QLabel("Save verified original assets from a chapter into a resumable local archive.")
        subtitle.setObjectName("subtitle")
        layout.addWidget(title)
        layout.addWidget(subtitle)

        card = QFrame()
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 16, 18, 18)
        card_layout.setSpacing(10)

        card_layout.addWidget(self._label("Chapter URL"))
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://arkwaifu.cc/EN/scores/...")
        card_layout.addWidget(self.url_edit)

        card_layout.addWidget(self._label("Save assets to"))
        path_row = QHBoxLayout()
        self.output_edit = QLineEdit(str(Path.home() / "Documents" / "Arknights_Archive"))
        self.output_edit.setPlaceholderText("Choose an output folder")
        self.browse_button = QPushButton("Browse…")
        self.browse_button.setObjectName("browse")
        self.browse_button.clicked.connect(self._browse_output)
        path_row.addWidget(self.output_edit, 1)
        path_row.addWidget(self.browse_button)
        card_layout.addLayout(path_row)

        settings = QHBoxLayout()
        settings.setSpacing(12)
        settings.addWidget(self._label("Request delay"))
        self.delay_spin = QDoubleSpinBox()
        self.delay_spin.setRange(0, 60)
        self.delay_spin.setSingleStep(0.25)
        self.delay_spin.setDecimals(2)
        self.delay_spin.setValue(1.0)
        self.delay_spin.setSuffix(" sec")
        settings.addWidget(self.delay_spin)
        settings.addSpacing(14)
        settings.addWidget(self._label("Concurrent downloads"))
        self.concurrency_spin = QSpinBox()
        self.concurrency_spin.setRange(1, 4)
        self.concurrency_spin.setValue(2)
        settings.addWidget(self.concurrency_spin)
        settings.addStretch(1)
        card_layout.addLayout(settings)
        layout.addWidget(card)

        actions = QHBoxLayout()
        actions.setSpacing(9)
        self.action_buttons: list[QPushButton] = []
        self._add_button(actions, "Crawl + Download", "all", primary=True)
        self._add_button(actions, "Crawl only", "crawl")
        self._add_button(actions, "Resume", "resume")
        self._add_button(actions, "Download discovered", "download")
        self._add_button(actions, "Retry failed", "retry")
        layout.addLayout(actions)

        status_row = QHBoxLayout()
        self.status_label = QLabel("Ready")
        self.status_label.setObjectName("status")
        status_row.addWidget(self.status_label)
        status_row.addStretch(1)
        status_row.addWidget(QLabel("Logs are also saved as crawler.log in the output folder."))
        layout.addLayout(status_row)

        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        layout.addWidget(self.progress)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setPlaceholderText("Crawl progress and download results will appear here.")
        self.log_view.setMaximumBlockCount(5000)
        layout.addWidget(self.log_view, 1)

        footer = QLabel("Original files are validated before saving. HTTP 403/429 responses stop the crawl.")
        footer.setObjectName("subtitle")
        layout.addWidget(footer)
        self.setCentralWidget(central)

    @staticmethod
    def _label(text: str) -> QLabel:
        label = QLabel(text)
        label.setProperty("class", "fieldLabel")
        label.setStyleSheet("color: #bdc8d7; font-weight: 600;")
        return label

    def _add_button(self, layout: QHBoxLayout, text: str, mode: str, primary: bool = False) -> None:
        button = QPushButton(text)
        if primary:
            button.setObjectName("primary")
        button.clicked.connect(lambda checked=False, selected=mode: self._start(selected))
        layout.addWidget(button)
        self.action_buttons.append(button)

    def _browse_output(self) -> None:
        initial = self.output_edit.text().strip() or str(Path.home() / "Documents")
        selected = QFileDialog.getExistingDirectory(
            self,
            "Choose archive output folder",
            initial,
            QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.DontResolveSymlinks,
        )
        if selected:
            self.output_edit.setText(selected)

    def _make_args(self, mode: str) -> SimpleNamespace:
        url = self.url_edit.text().strip()
        if mode in {"all", "crawl"} and not url:
            raise ValueError("Enter a chapter URL first.")
        output = self.output_edit.text().strip()
        if not output:
            raise ValueError("Choose an output folder first.")
        return SimpleNamespace(
            url=url if mode in {"all", "crawl"} else None,
            resume=mode == "resume",
            download_only=mode == "download",
            retry_failed=mode == "retry",
            crawl_only=mode == "crawl",
            output=output,
            max_concurrency=self.concurrency_spin.value(),
            request_delay=self.delay_spin.value(),
            retry_count=3,
            headed=False,
            max_assets=0,
        )

    def _start(self, mode: str) -> None:
        if self.worker and self.worker.isRunning():
            return
        try:
            args = self._make_args(mode)
            output = Path(args.output).expanduser().resolve()
            output.mkdir(parents=True, exist_ok=True)
        except (ValueError, OSError) as exc:
            QMessageBox.critical(self, "Cannot start", str(exc))
            return

        self.log_view.clear()
        self.status_label.setText("Running…")
        self.progress.setRange(0, 0)
        self._set_controls_enabled(False)
        self.worker = CrawlWorker(args, output)
        self.worker.log_line.connect(self.log_view.appendPlainText)
        self.worker.result.connect(self._on_finished)
        self.worker.failed.connect(self._on_failed)
        self.worker.finished.connect(lambda: self._set_controls_enabled(True))
        self.worker.start()

    def _set_controls_enabled(self, enabled: bool) -> None:
        self.url_edit.setEnabled(enabled)
        self.output_edit.setEnabled(enabled)
        self.browse_button.setEnabled(enabled)
        self.delay_spin.setEnabled(enabled)
        self.concurrency_spin.setEnabled(enabled)
        for button in self.action_buttons:
            button.setEnabled(enabled)
        if enabled:
            self.progress.setRange(0, 1)
            self.progress.setValue(0)

    def _on_finished(self, status: str) -> None:
        self.status_label.setText(status)

    def _on_failed(self, message: str) -> None:
        self.status_label.setText("Stopped with an error")
        QMessageBox.critical(self, "Crawler error", message)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, "Crawl in progress", "Wait for the current operation to finish before closing.")
            event.ignore()
            return
        event.accept()


def self_test() -> int:
    try:
        app = QApplication.instance() or QApplication(["ArkwaifuDownloader-self-test"])
        window = DownloaderApp()
        test_folder = str(Path.home() / "Documents")
        window.output_edit.clear()
        with patch.object(QFileDialog, "getExistingDirectory", return_value=test_folder):
            window._browse_output()
        if window.output_edit.text() != test_folder:
            raise RuntimeError("The folder picker did not update the output path.")
        window.show()
        app.processEvents()
        window.close()

        from playwright.async_api import async_playwright

        async def verify_browser() -> str:
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                version = browser.version
                await browser.close()
                return version

        print(f"Qt UI: OK; Chromium: {asyncio.run(verify_browser())}")
        return 0
    except Exception as exc:
        print(f"Self-test failed: {exc}", file=sys.stderr)
        return 1


def main() -> int:
    if "--self-test" in sys.argv:
        return self_test()
    app = QApplication(sys.argv)
    app.setApplicationName("Arkwaifu Archive Downloader")
    app.setStyle("Fusion")
    window = DownloaderApp()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
