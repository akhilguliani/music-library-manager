# Model Analysis (2026-12-10)

How good is each classifier the tagging uses, and where would the user's
labeling time help most? Reproduce with
`python docs/development/session-scripts/model_analysis.py` (about 10 s;
raw numbers in `model_analysis.json`).

Metrics: **AUC** = how well a score ranks positives above negatives (0.5 =
chance, 1.0 = perfect). **CV** = cross-validated (scored on tracks the model
did not train on). External labels: Last.fm tags (1,127 confirmed tracks),
tempo-verified ReccoBeats features (4,774), the user's hand tags, the Genre
field (12,422 tracks), and the Elements lists (600 seeds).

## Summary

| Model | Quality | Main limit | Fix |
|-------|---------|------------|-----|
| Energy 1-10 | Good: 0.79 rank corr. with MIK (CV), 0.71 with ReccoBeats | MIK itself clusters 4-7 | None needed now |
| Dance pace (chill/groove/drive) | Good: 0.70 with ReccoBeats energy; `#Mellow` → chill AUC 0.81 | Your `#HighEnergy` means something else (AUC 0.50) | Learn your own tag (see below) |
| Dance: female-vocal, instrumental, acoustic, dreamy | Good: Last.fm AUC 0.83 / 0.93 / 0.83 / 0.81 | Gender head weak for male voices (0.61) | Fine as is |
| Dance: sensual, romantic, playful, epic, dark | **Unverified**: no external source covers them | Generic mood heads, never checked against you | Quick yes/no labels |
| Elements | Fair: 68% CV agreement with your lists (chance 25%) | **Label noise** in title-picked lists; Water↔Wind | Review disagreements, add negatives |
| Style (zouk / kizomba / desi / latin / house) | **Not built yet**, but feasible: CV AUC 0.91 / 0.95 / 0.93 / 0.91 / 0.86 from the Genre field | Discogs' own zouk class is weak (0.61) | Build it (Phase 6), no new labels needed |

## 1. Elements

CV confusion (rows = your list, columns = model):

| | earth | water | fire | wind |
|---|---|---|---|---|
| **earth** | 119 | 7 | 16 | 8 |
| **water** | 19 | 76 | 8 | 47 |
| **fire** | 22 | 11 | 110 | 7 |
| **wind** | 3 | 47 | 1 | 99 |

Agreement per list:

| Strong (≥ 72%) | Weak (≤ 60%) |
|---|---|
| Flame 94%, Roots 84%, Quake 78%, Soil 76%, Breeze 74%, Wildfire 74%, Breath 72% | **Storm Tide 36%**, Embers 52%, Gale 52%, Still Water 56%, River 60% |

- **Water vs Wind** is the main confusion (94 of 300 seeds), and it is the
  most common close call in the library (986 tracks). The weak lists are the
  ones picked by title words ("Storm", "Embers", "Gale").
- **Learning curve**: 25% of seeds → 61%, 50% → 65%, 75% → 66%, 100% →
  68%. Accuracy still rises but slowly. More examples of the same kind
  help less than **fixing wrong examples and adding "not this" examples**.
- 196 seed tracks disagree with the model (cross-validated):
  `element_seed_disagreements.json`. Reviewing them is the highest-value
  labeling task.
- Country and acoustic pop score as Wind because the Gale list is acoustic
  covers; without negatives the model cannot tell them apart.

## 2. Dance tags

| Tag | External check | Result |
|---|---|---|
| instrumental | Last.fm "instrumental" (20) | AUC 0.93 |
| female-vocal | Last.fm "female vocalists" (175) | AUC 0.83 |
| acoustic | Last.fm "acoustic" (50); ReccoBeats acousticness | AUC 0.83; ρ 0.57 |
| dreamy | Last.fm dreamy/ambient/chillout (37) | AUC 0.81 |
| melancholic | ReccoBeats valence (inverted) | ρ 0.51 |
| playful / uplifting | ReccoBeats valence | ρ 0.48 / 0.39 |
| dark | ReccoBeats valence (inverted) | ρ 0.40 |
| pace (drive score) | ReccoBeats energy | ρ 0.70 |
| sensual, romantic, epic | — | **No usable external labels** (Last.fm: 3, 9, 0 tracks) |

Your hand tags against ours:

| Your tag | Our tag | AUC | Learnable from sound? (CV AUC) |
|---|---|---|---|
| `#Mellow` (43) | chill | 0.81 | 0.83 |
| `#Emotional` (83) | melancholic | 0.69 | 0.73 |
| `#HighEnergy` (34) | drive | **0.50** | 0.69 |
| `#Tribal` (23) | percussive | **0.37** | 0.83 |
| `#ClearBeat` (100) | — | — | 0.80 |

`#Tribal` and `#HighEnergy` mean something our generic tags don't capture
(`#HighEnergy` tracks are mostly DJ Alexy trap/drop zouk edits). A model
trained on *your* tags already reaches 0.69-0.83 AUC with 23-100 examples,
so personal tags are learnable: more examples of them pay off directly.

## 3. Essentia heads (inputs to the tags)

| Head | Check | Result |
|---|---|---|
| voice_instrumental | Last.fm instrumental | AUC 0.93 |
| gender | Last.fm female / male vocalists | 0.82 / 0.61 |
| arousal | ReccoBeats energy | ρ 0.66 |
| mood_acoustic | ReccoBeats acousticness | ρ 0.57 |
| mood_happy / valence | ReccoBeats valence | ρ 0.56 / 0.43 |
| danceability | ReccoBeats danceability | ρ 0.47 |

The generic heads (trained on Western pop / MSD) are noisy on this library,
especially valence and danceability. Classifiers trained on the EffNet
embedding with *your* labels do better (see style below), which supports
the Phase 6 direction.

## 4. Style (Phase 6 preview)

Labels taken from the Genre field only; ridge on the embedding, 5-fold CV:

| Style | Positives | CV AUC |
|---|---|---|
| kizomba family | 268 | 0.95 |
| bollywood / desi | 1,090 | 0.93 |
| zouk | 1,937 | 0.91 (Discogs' zouk class: 0.61) |
| reggaeton / latin | 318 | 0.91 |
| house | 170 | 0.86 |

A style classifier is the best next model: strong, needs no new labels, and
unlocks the zouk / kizomba / other split for the folders and play-path
lists. Genre-field noise ("www.songs.pk", "other", "zoukable chill") caps it;
a one-time cleanup map would help.

## 5. Labeling plan (by value per minute)

1. **Review the 196 element seed disagreements** (~40 min): keep, move to
   another element, or drop. Fixes the weak lists (Storm Tide, Embers,
   Gale, Still Water).
2. **Two short queues of 50** (~30 min): "Water or Wind?" from the closest
   calls, and "Wind or no element?" from the country/acoustic tracks the
   model calls Wind (negatives).
3. **Yes/no on 50 tracks each for sensual, romantic, playful, epic, dark**
   (~10 min per tag): the only way to measure these, and the answers
   recalibrate their thresholds.
4. **Keep using your own tags** (`#HighEnergy`, `#Tribal`, `#ClearBeat`,
   `#Emotional`, `#Mellow`) while preparing sets; at 50+ each they become
   trainable suggestions (Phase 6).
5. **Style**: no labeling; optionally confirm a Genre cleanup map.

After 1-2, refit elements (`analyze elements --reseed` or from the labels)
and re-run this analysis to measure the gain.
