# Clipper due diligence (Dec 2026): Higgsfield teardown + what top shorts actually do

Purpose: check the clipper (docs 05–15, 31–32) against (a) Higgsfield's clipping product and (b) current creator and
platform guidance on what makes short-form gaming clips perform. Ends with the gaps found and where each is handled.

## 1. Higgsfield's clipping, reverse-engineered

What Higgsfield publicly ships for clipping (as of Dec 2026):

| Higgsfield capability | Source | Our equivalent |
|---|---|---|
| Paste a YouTube link, the agent "finds the strongest moment" and cuts N vertical clips ("cut it into 5 clips based on the most viral moments") | higgsfield.ai/ai-short-video-generator; Personal Clipper in Supercomputer; alphasignal.ai write-up | Heatmap (05) from chat velocity, audio, voice, viewer clips, game events, reaction (32), gameplay typing (31); window picking with separation and per-hour caps |
| "Detects highlights, strips silence and filler, captions every line, and reframes to each platform" | higgsfield.ai/ai-video-editor | Dead-air cuts (`builder/plan.py: dead_air_cuts`), captions (11), reframe/layout (10) |
| Subtitle font chosen per request (example: Bebas Neue) | alphasignal.ai | Style profiles (13) carry fonts, sizes, colors; A/B tested text modes (11) |
| Aspect-ratio conversion to 9:16 | postium.ru, alphasignal.ai | Reframe (10): stacked creator-top/gameplay-bottom favorite, A/B tested layouts |
| Upscale to 4K after the fact | higgsfield.ai/ai-short-video-generator | Not needed: we render from the 1080p60 source; platforms cap Shorts at 1080p |
| "Ask for changes in the chat" revisions | higgsfield.ai/ai-short-video-generator | Deliberately absent: the pipeline is fully automatic; performance feedback (22) replaces human revisions |
| Shorts Studio templates copy a reference edit's cut timing, layout, typography and transitions | higgsfield.ai/blog/how-to-make-youtube-shorts-with-ai | Style study (13) extracts the same properties from top GTA clip channels |

How "strongest moment" is chosen is not documented by Higgsfield; the Claude/MCP variant has the LLM pick
"viral-potential moments" from the transcript. That is transcript-only selection. Ours is stronger for streams because
it uses live signals Higgsfield can't see from a finished YouTube video: chat velocity and reaction mix, Twitch/Kick
viewer clips (people voting with the clip button), viewer jumps, game events and the creator's own reaction baseline.

Verdict: functional parity on every clipping step Higgsfield exposes; we exceed it on moment selection. Two items
Higgsfield implies that we should make explicit: captions on *every* spoken line as an A/B arm (we default to a
single hook headline, which stays the favorite), and a check that the opening frame itself is strong (added below).

## 2. What creators and platform data say works (2026)

- **The first 1–2 seconds decide distribution.** YouTube and TikTok test each short on a small seed audience and stop
  pushing it if viewers swipe away. The Shorts metric to watch is "viewed vs swiped away"; average percentage viewed
  and rewatches/loops come next. (vidIQ, fliki.ai summarizing YouTube Help, quso.ai)
- **Start in the middle of the action.** Mid-sentence for speech, about one second before impact for gameplay; never
  a loading screen or menu. Front-load the payoff, then explain. (streamhub.world, stream-rise.com, opus.pro analysis
  of 13.5M clips)
- **The first frame and the first line must agree.** Whatever the opening frame promises, audio confirms within a
  second. (opus.pro)
- **Captions are mandatory**: most viewers scroll muted; proofread names. (dev.to/clamper_ai, opus.pro)
- **Shorter, fully watched beats longer, half watched.** A 20 s short watched fully outperforms a 60 s one abandoned
  halfway; loop-friendly endings add rewatches. TikTok monetization still needs 60 s+, hence a separate long version.
- **Typical lengths:** TikTok 15–30 s, Shorts 30–60 s for stream clips (ssemble.com); clip channels mostly 20–45 s
  with the streamer's face filling the top of the frame and word-by-word or headline captions (clipspeed.ai).
- **Volume and consistency matter:** channels posting steadily get more seed tests. (clipspeed.ai, clamper_ai)

## 3. Gap check against our docs and code

| Practice | Status |
|---|---|
| Cold open / payoff-first hook | Have: 09 places the 1–3 s hook at 0:00 when the style profile uses cold opens |
| Start ~1 s before impact, cut on sentence edges/silences | Have: 09 start/end candidates; 31 type-specific boundaries |
| Dead-air removal inside the clip | Have: `dead_air_cuts` (only when nothing happens on screen) |
| Short + long (61–90 s TikTok) versions, loop variant | Have: 09 version table |
| Captions; hook headline vs full subtitles A/B | Have: 11 |
| Strong opening frame (no loading screen, menu, black, map, pause) | **Specified** in 15 (opening-frame check); to build |
| Optimize for viewed-vs-swiped and loops, not raw views | **Specified** in 22 (early-retention weighting where a platform exposes it); to build |
| Face fills the top band, gameplay below | Have: 10 stacked layout favorite, A/B tested |
| Proofread names in captions | Have: 06 initial prompt with game vocabulary; creator names from radar added to the prompt |

## 4. What still needs proof

The docs and code cover the practices above, but nothing has been proven on real output yet: until 2026-12-04 the
Mac produced zero renders because heatmap scoring crashed every cycle (fixed in 9092252). After the restart, the first
renders get reviewed frame by frame against this checklist (hook in the first second, opening frame, caption
legibility, face framing, ending), and any misses become fixes plus backtest cases (30).
