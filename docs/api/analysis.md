# Analysis API

## Energy Analyzer

::: vdj_manager.analysis.energy
    options:
      show_source: true
      members:
        - EnergyAnalyzer

## Audio Features

::: vdj_manager.analysis.audio_features
    options:
      show_source: true
      members:
        - AudioFeatureExtractor
        - MixedInKeyReader
        - fold_tempo
        - estimate_felt_tempo
        - segment_offsets
        - integrated_loudness
        - loudness_range
        - estimate_mode

## Feature Store

::: vdj_manager.analysis.feature_store
    options:
      show_source: true
      members:
        - analyze_features_single
        - load_cached_features

## Model Suite

::: vdj_manager.analysis.model_suite
    options:
      show_source: true
      members:
        - ModelSuite
        - get_process_suite
        - encode_embedding
        - decode_embedding

## Track Selection

::: vdj_manager.analysis.track_filter
    options:
      show_source: true
      members:
        - skip_reason
        - select_tracks
        - TrackResolver
        - stratified_sample
        - top_level_folder

## Mood Backend

::: vdj_manager.analysis.mood_backend
    options:
      show_source: true
      members:
        - MoodBackend
        - MoodModel
        - get_backend

## Online Mood

::: vdj_manager.analysis.online_mood
    options:
      show_source: true
      members:
        - lookup_online_mood
        - LastFmLookup
        - MusicBrainzLookup
        - TagToMoodMapper

## Online Metadata

::: vdj_manager.metadata.resolver
    options:
      show_source: true
      members:
        - resolve_identity
        - enrich
        - resolve_and_cache
        - MetadataClients

::: vdj_manager.metadata.matching
    options:
      show_source: true
      members:
        - TrackQuery
        - query_from_song
        - score_candidate
        - valid_isrc

## Tag Vocabularies

::: vdj_manager.analysis.dance_vocab
    options:
      show_source: true
      members:
        - Vocabulary
        - Calibration
        - Scorer
        - calibrate

::: vdj_manager.analysis.vocab_tagging
    options:
      show_source: true
      members:
        - prepare_run
        - apply_run

::: vdj_manager.analysis.user2_tags
    options:
      show_source: true
      members:
        - plan_user2

::: vdj_manager.analysis.tag_history
    options:
      show_source: true
      members:
        - TagHistory
