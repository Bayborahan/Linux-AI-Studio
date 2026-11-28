"""Uyumluluk köprüsü — modüler çekirdek artık core/music/ paketi altındadır."""
from core.music import (  # noqa: F401
    NATIVE_MUSIC_BINS,
    ENGINE_SPEC_META,
    MUSIC_LIBRARY_DB,
    DEFAULT_MUSIC_OUTPUT_DIR,
    WAVEFORM_BARS,
    get_music_output_dir,
    extract_waveform_and_duration,
    export_audio_format,
    inspect_music_bundle,
    MusicLibraryStore,
    MusicAIPromptWorker,
    MusicEngineManager,
)
