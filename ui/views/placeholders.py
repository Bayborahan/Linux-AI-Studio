from PyQt6.QtWidgets import QWidget, QVBoxLayout, QLabel, QComboBox, QHBoxLayout

class GenericStudioView(QWidget):
    def __init__(self, studio_type: str, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        header = QLabel(f"Linux AI — {studio_type}")
        header.setProperty("role", "page-title")
        layout.addWidget(header)

        row = QHBoxLayout()
        row.addWidget(QLabel("Motor / Model:"))
        combo = QComboBox()
        combo.addItems(["Otomatik (Vulkan / CUDA / CPU)"])
        row.addWidget(combo)
        row.addStretch()
        layout.addLayout(row)

        info = QLabel(f"{studio_type} modülü aktif motorlara bağlanmaya hazır.")
        info.setProperty("role", "muted")
        layout.addWidget(info)
        layout.addStretch()
