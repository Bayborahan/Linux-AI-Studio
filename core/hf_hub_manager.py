"""Uyumluluk köprüsü — modüler HF çekirdeği artık core/hf/ paketi altındadır."""
from core.hf import (  # noqa: F401
    HF_BASE, HF_API, HF_DOWNLOADS_DB, HF_CATEGORY_TABS, HF_SUBTABS,
    HF_QUICK_FILTERS, HF_SORT_OPTIONS, get_hf_headers,
    matches_category_and_subtab, resolve_download_target_dir,
    HFSearchWorker, HFRepoDetailWorker, _MultiSegmentDownloadWorker, HFDownloadManager
)
