//! Speech/silence accumulation, extracted from the mic-capture thread so it can be
//! driven by any audio source (one `VadSegmenter` instance per source).

const SPEECH_PROB_THRESHOLD: f32 = 0.5;
pub const SILENCE_FRAMES_TO_END: u32 = 20; // ~600ms of 512-sample @16kHz frames
/// Silent frames after which a pause gives a `SpeechPaused` copy of the turn so far, for a draft
/// transcription. ~192 ms: longer than the gap inside a word, far before the end of the turn.
/// `STT_DRAFT_SILENCE_MS` changes it, 0 disables it.
pub const DEFAULT_DRAFT_SILENCE_FRAMES: u32 = 6;
/// One VAD frame: 512 samples at 16 kHz.
const FRAME_MS: u32 = 32;
/// A segment carrying less speech than this never reaches Whisper. One frame above the
/// threshold used to open a segment, and Whisper always returns *something*: a 160ms cough
/// came back as "Merci d'avoir regardé cette vidéo !", a 224ms one as "Salut !". `main.rs`
/// published those, since the only filter was an empty string — so the entity answered a
/// throat clear out loud and wrote the exchange to memory.
/// Silero itself rejects silence, white noise and clicks (prob <= 0.10), so the trigger is
/// specifically a *speech-shaped* sound too short to be a word: a cough, an "ah", one word
/// from someone else in the room.
/// 8 frames is ~256ms; the shortest real word in the bench corpus ("Bon.") carries 13.
/// See docs/audits/io_oreilles-2026-09-07.md, F1.
const MIN_SPEECH_FRAMES: u32 = 8;
/// Hard ceiling on one chunk of audio handed to Whisper. ct2rs splits anything longer into
/// one 30s window per 30s of audio and runs them as one batch (`ct2rs` whisper.rs:101), so an
/// uncapped buffer costs unbounded VRAM and latency, and loses text at every window joint —
/// measured 2306 MiB and 604 ms on 95s of speech. 25s leaves room for the ~672ms silence tail
/// inside a single window. See docs/audits/io_oreilles-2026-09-07.md, F2.
const MAX_CHUNK_SAMPLES: usize = 25 * 16_000;
/// A forced cut prefers to land in a pause, so no word is split and no audio is repeated.
/// The pause must be recent enough that the emitted chunk is not far below the ceiling.
const MIN_CHUNK_SAMPLES: usize = 15 * 16_000;
/// Fallback when the speaker never paused: cut flat, and carry this much audio into the next
/// chunk so the split word appears whole in it.
const HARD_CUT_OVERLAP_SAMPLES: usize = 16_000 / 2; // 500 ms
/// Audio kept ahead of the first speech frame. Silero needs a moment to cross the threshold,
/// so the attack of the first word is already in the past when the segment opens — and Whisper
/// mangles a word whose attack is missing: cutting 100/200/300 ms off the start turns
/// "J'ai lancé le benchmark" into "et lance le…" then "Lance le…".
/// Measured on the 20 segments of the bench corpus, Silero fires 0 frames after the acoustic
/// onset in the median and 3 frames (96 ms) in the worst case. 7 frames is 2.3x that worst
/// case; the margin costs ~2 ms, because Whisper pads every segment to 30 s anyway.
/// See docs/audits/io_oreilles-2026-09-07.md, F4.
const PREROLL_FRAMES: usize = 7; // ~224 ms
const PREROLL_SAMPLES: usize = PREROLL_FRAMES * 512;

/// `STT_DRAFT_SILENCE_MS` as a number of silent frames, rounded up to a full frame. The result
/// stays below `SILENCE_FRAMES_TO_END`: a draft at the end of the turn is useless. 0 disables.
pub fn draft_silence_frames(env: Option<&str>) -> u32 {
    let Some(value) = env.map(str::trim).filter(|v| !v.is_empty()) else {
        return DEFAULT_DRAFT_SILENCE_FRAMES;
    };
    match value.parse::<u32>() {
        Ok(ms) => ms.div_ceil(FRAME_MS).min(SILENCE_FRAMES_TO_END - 1),
        Err(e) => {
            tracing::warn!("STT_DRAFT_SILENCE_MS={value} is not a number of ms ({e}): default kept.");
            DEFAULT_DRAFT_SILENCE_FRAMES
        }
    }
}

/// What a chunk of audio sent to the STT thread is.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SegmentKind {
    /// Copy of an open turn during a pause (`SpeechPaused`). Best effort: it can be dropped.
    Draft,
    /// Forced cut of a long turn (`SpeechContinues`): the speaker has not stopped.
    Partial,
    /// End of the turn (`SpeechEnded`).
    Final,
}

/// What happened when a scored frame was pushed into the segmenter.
pub enum FrameOutcome {
    Idle,
    SpeechStarted,
    /// The segment now holds `MIN_SPEECH_FRAMES` of speech: it is a word, not a cough.
    /// Given once for each turn, also when the turn is long and cut. `main.rs` publishes
    /// `io.user.voice.activity` here, so the lobe_frontal does not take the floor.
    SpeechConfirmed,
    Speaking,
    /// The buffer hit `MAX_CHUNK_SAMPLES` and the speaker has **not** stopped. Transcribe this
    /// chunk now to hide its cost behind the ongoing speech, but hold the text: publishing it
    /// would make the entity answer half a sentence while the person is still talking.
    SpeechContinues(Vec<f32>),
    /// A pause inside an open turn: a **copy** of the buffer, given once for each pause. The
    /// copy is completed with digital silence to the length the final segment has if no speech
    /// follows. The turn goes on, and the segmenter state does not change.
    SpeechPaused(Vec<f32>),
    SpeechEnded(Vec<f32>),
    /// The segment ended, but it held too little speech to be worth transcribing.
    /// The frame count rides along so the logs can settle `MIN_SPEECH_FRAMES` on real audio.
    SpeechDiscarded { speech_frames: u32 },
}

pub struct VadSegmenter {
    speech_buffer: Vec<f32>,
    is_speaking: bool,
    silence_frames: u32,
    speech_frames: u32,
    /// Offset in `speech_buffer` just after the most recent silence frame: the preferred cut
    /// point. `None` until a pause appears in the current buffer.
    last_pause_at: Option<usize>,
    /// True once this utterance has already given a `SpeechContinues` chunk. It waives the
    /// `MIN_SPEECH_FRAMES` rule on the final chunk: the tail of a long sentence is short by
    /// nature, and dropping it would also drop the text held for the whole utterance.
    emitted_partial: bool,
    /// The most recent idle frames, kept so the segment can open before the first speech frame.
    /// ponytail: `Vec` avec `drain`, pas de `VecDeque`. 3584 échantillons déplacés toutes les
    /// 32 ms, c'est gratuit, et `append` vide le tampon dans le segment en une ligne.
    preroll: Vec<f32>,
    /// Silent frames that give a `SpeechPaused`; 0 gives none.
    draft_silence_frames: u32,
}

impl VadSegmenter {
    pub fn new() -> Self {
        Self {
            speech_buffer: Vec::new(),
            is_speaking: false,
            silence_frames: 0,
            speech_frames: 0,
            last_pause_at: None,
            emitted_partial: false,
            preroll: Vec::with_capacity(PREROLL_SAMPLES + 512),
            draft_silence_frames: DEFAULT_DRAFT_SILENCE_FRAMES,
        }
    }

    /// Change the pause length that gives a `SpeechPaused` (see `draft_silence_frames`).
    pub fn draft_after(mut self, silence_frames: u32) -> Self {
        self.draft_silence_frames = silence_frames;
        self
    }

    /// Split the buffer at the ceiling and keep the remainder for the next chunk.
    fn force_cut(&mut self) -> FrameOutcome {
        let cut = match self.last_pause_at {
            // Cut inside the pause: the chunk ends on silence and the next one starts on a
            // word boundary, so nothing is split and nothing is repeated.
            Some(at) if at >= MIN_CHUNK_SAMPLES => at,
            // ponytail: pas de déduplication du recouvrement. Le mot coupé est entier dans le
            // morceau suivant, mais sa moitié reste à la fin du précédent : la jointure lit
            // « la synthè synthèse vocale ». Chemin rare (il faut 15 s sans une seule pause
            // détectée). Si ça se voit, aligner le suffixe du morceau N sur le préfixe de N+1.
            _ => self.speech_buffer.len() - HARD_CUT_OVERLAP_SAMPLES,
        };
        let rest = self.speech_buffer.split_off(cut);
        let chunk = std::mem::replace(&mut self.speech_buffer, rest);
        self.last_pause_at = None;
        self.speech_frames = 0;
        self.emitted_partial = true;
        FrameOutcome::SpeechContinues(chunk)
    }

    /// The turn so far, with zeros added until its silence tail is as long as the one of a
    /// final segment (`SILENCE_FRAMES_TO_END + 1` frames). With the short real tail only, the
    /// draft text rarely equals the final text (README, "Draft transcription").
    fn draft_copy(&self) -> Vec<f32> {
        // `draft_after` accepts any value: a pause at or above the end never reaches here.
        let missing = (SILENCE_FRAMES_TO_END + 1).saturating_sub(self.silence_frames) as usize;
        let len = self.speech_buffer.len() + missing * 512;
        let mut copy = Vec::with_capacity(len);
        copy.extend_from_slice(&self.speech_buffer);
        copy.resize(len, 0.0);
        copy
    }

    /// Feed one VAD-scored frame (its probability of containing speech).
    pub fn push_frame(&mut self, frame: &[f32], prob: f32) -> FrameOutcome {
        if prob > SPEECH_PROB_THRESHOLD {
            let just_started = !self.is_speaking;
            if just_started {
                // Le pre-roll n'est pas de la parole : il ne compte pas dans `speech_frames`,
                // donc il ne peut pas sauver un bruit court du rejet de MIN_SPEECH_FRAMES.
                self.speech_buffer.append(&mut self.preroll);
            }
            self.is_speaking = true;
            self.silence_frames = 0;
            self.speech_frames += 1;
            self.speech_buffer.extend_from_slice(frame);
            if self.speech_buffer.len() >= MAX_CHUNK_SAMPLES {
                // Only the speech branch checks the ceiling. Crossing it during the silence
                // tail would carve off a chunk that the natural end closes 672ms later anyway,
                // and the buffer still stays under 30s (25s + 512 + 21 frames = 25.7s).
                self.force_cut()
            } else if just_started {
                FrameOutcome::SpeechStarted
            } else if self.speech_frames == MIN_SPEECH_FRAMES && !self.emitted_partial {
                FrameOutcome::SpeechConfirmed
            } else {
                FrameOutcome::Speaking
            }
        } else if self.is_speaking {
            self.speech_buffer.extend_from_slice(frame);
            self.silence_frames += 1;
            self.last_pause_at = Some(self.speech_buffer.len());
            if self.silence_frames > SILENCE_FRAMES_TO_END {
                self.is_speaking = false;
                let segment = std::mem::take(&mut self.speech_buffer);
                let speech_frames = std::mem::take(&mut self.speech_frames);
                let emitted_partial = std::mem::take(&mut self.emitted_partial);
                self.last_pause_at = None;
                // L'audio d'avant ce tour est parti dans le segment : le garder ferait
                // démarrer le tour suivant sur du son déjà transcrit.
                self.preroll.clear();
                if speech_frames < MIN_SPEECH_FRAMES && !emitted_partial {
                    // ponytail: on compte les trames de parole, pas la longueur du segment.
                    // Une pause au milieu d'un mot gonfle le buffer sans gonfler ce compteur,
                    // donc un "oui" hésitant reste jugé sur sa parole réelle.
                    FrameOutcome::SpeechDiscarded { speech_frames }
                } else {
                    FrameOutcome::SpeechEnded(segment)
                }
            } else if self.silence_frames == self.draft_silence_frames
                && (self.speech_frames >= MIN_SPEECH_FRAMES || self.emitted_partial)
            {
                // `silence_frames` only grows during a pause, so `==` fires once per pause.
                FrameOutcome::SpeechPaused(self.draft_copy())
            } else {
                FrameOutcome::Speaking
            }
        } else {
            self.preroll.extend_from_slice(frame);
            if self.preroll.len() > PREROLL_SAMPLES {
                self.preroll.drain(0..self.preroll.len() - PREROLL_SAMPLES);
            }
            FrameOutcome::Idle
        }
    }
}

impl Default for VadSegmenter {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn frame(fill: f32) -> Vec<f32> {
        vec![fill; 512]
    }

    #[test]
    fn stays_idle_on_silence() {
        let mut seg = VadSegmenter::new();
        for _ in 0..10 {
            assert!(matches!(seg.push_frame(&frame(0.0), 0.1), FrameOutcome::Idle));
        }
    }

    #[test]
    fn reports_speech_started_once_then_speaking() {
        let mut seg = VadSegmenter::new();
        assert!(matches!(seg.push_frame(&frame(1.0), 0.9), FrameOutcome::SpeechStarted));
        assert!(matches!(seg.push_frame(&frame(1.0), 0.9), FrameOutcome::Speaking));
    }

    #[test]
    fn confirms_speech_once_for_each_turn_even_across_a_forced_cut() {
        let mut seg = VadSegmenter::new();
        // 2000 trames, c'est 64 s : au moins deux coupes forcées à 25 s.
        let confirmed = (0..2000)
            .filter(|_| matches!(seg.push_frame(&frame(1.0), 0.9), FrameOutcome::SpeechConfirmed))
            .count();
        assert_eq!(confirmed, 1);
    }

    #[test]
    fn a_cough_is_never_confirmed() {
        let mut seg = VadSegmenter::new();
        for _ in 0..MIN_SPEECH_FRAMES - 1 {
            assert!(!matches!(seg.push_frame(&frame(1.0), 0.9), FrameOutcome::SpeechConfirmed));
        }
    }

    #[test]
    fn brief_silence_does_not_end_utterance() {
        let mut seg = VadSegmenter::new();
        seg.push_frame(&frame(1.0), 0.9); // start
        for _ in 0..SILENCE_FRAMES_TO_END {
            assert!(matches!(seg.push_frame(&frame(0.0), 0.1), FrameOutcome::Speaking));
        }
        // Still speaking: recovers before the cutoff is exceeded.
        assert!(matches!(seg.push_frame(&frame(1.0), 0.9), FrameOutcome::Speaking));
    }

    /// Pousse `speech` trames de parole puis assez de silence pour fermer le segment.
    fn utterance(seg: &mut VadSegmenter, speech: u32) -> FrameOutcome {
        for _ in 0..speech {
            seg.push_frame(&frame(1.0), 0.9);
        }
        for _ in 0..SILENCE_FRAMES_TO_END {
            seg.push_frame(&frame(0.0), 0.1);
        }
        seg.push_frame(&frame(0.0), 0.1)
    }

    #[test]
    fn sustained_silence_ends_utterance_with_full_buffer() {
        let mut seg = VadSegmenter::new();
        let speech = MIN_SPEECH_FRAMES;
        match utterance(&mut seg, speech) {
            // La queue de silence reste dans le segment : Whisper la remplit jusqu'à 30 s de
            // toute façon, et la couper coûterait la fin du dernier mot.
            FrameOutcome::SpeechEnded(segment) => assert_eq!(
                segment.len(),
                512 * (speech as usize + SILENCE_FRAMES_TO_END as usize + 1)
            ),
            _ => panic!("expected SpeechEnded"),
        }
    }

    #[test]
    fn buffer_clears_after_ending_and_is_idle_again() {
        let mut seg = VadSegmenter::new();
        assert!(matches!(utterance(&mut seg, MIN_SPEECH_FRAMES), FrameOutcome::SpeechEnded(_)));
        assert!(matches!(seg.push_frame(&frame(0.0), 0.1), FrameOutcome::Idle));
    }

    #[test]
    fn a_burst_too_short_to_be_a_word_is_discarded() {
        // Une toux, un raclement de gorge : Silero les score à 1.00, le segment s'ouvre.
        // Sans ce filtre, Whisper renvoie "Merci." ou "Salut !" et le cortex y répond.
        let mut seg = VadSegmenter::new();
        assert!(matches!(
            utterance(&mut seg, 1),
            FrameOutcome::SpeechDiscarded { speech_frames: 1 }
        ));
    }

    #[test]
    fn the_threshold_keeps_the_shortest_real_word() {
        let mut seg = VadSegmenter::new();
        assert!(matches!(
            utterance(&mut seg, MIN_SPEECH_FRAMES - 1),
            FrameOutcome::SpeechDiscarded { .. }
        ));
        // 13 trames : "Bon." du corpus de bench, la parole réelle la plus courte mesurée.
        let mut seg = VadSegmenter::new();
        assert!(matches!(utterance(&mut seg, 13), FrameOutcome::SpeechEnded(_)));
    }

    #[test]
    fn a_discard_leaves_no_audio_behind_for_the_next_utterance() {
        let mut seg = VadSegmenter::new();
        assert!(matches!(utterance(&mut seg, 1), FrameOutcome::SpeechDiscarded { .. }));
        let speech = MIN_SPEECH_FRAMES;
        match utterance(&mut seg, speech) {
            FrameOutcome::SpeechEnded(segment) => assert_eq!(
                segment.len(),
                512 * (speech as usize + SILENCE_FRAMES_TO_END as usize + 1)
            ),
            _ => panic!("le segment rejeté a pollué le suivant"),
        }
    }

    /// Pousse `n` trames de parole et rend les morceaux que la coupe forcée a produits.
    fn speak(seg: &mut VadSegmenter, n: usize) -> Vec<Vec<f32>> {
        let mut chunks = Vec::new();
        for _ in 0..n {
            if let FrameOutcome::SpeechContinues(c) = seg.push_frame(&frame(1.0), 0.9) {
                chunks.push(c);
            }
        }
        chunks
    }

    fn pause(seg: &mut VadSegmenter, n: usize) {
        for _ in 0..n {
            seg.push_frame(&frame(0.0), 0.1);
        }
    }

    /// Trames de parole nécessaires pour atteindre le plafond depuis un tampon vide.
    const FRAMES_TO_CEILING: usize = MAX_CHUNK_SAMPLES.div_ceil(512);

    #[test]
    fn a_long_turn_is_cut_instead_of_growing_without_a_limit() {
        let mut seg = VadSegmenter::new();
        let chunks = speak(&mut seg, FRAMES_TO_CEILING);
        assert_eq!(chunks.len(), 1, "le plafond doit produire exactement un morceau");
        assert!(chunks[0].len() <= MAX_CHUNK_SAMPLES);
    }

    #[test]
    fn no_chunk_ever_reaches_the_30s_whisper_window() {
        // 90 s de parole d'affilée, sans une seule pause : le pire cas.
        const WINDOW: usize = 30 * 16_000;
        let mut seg = VadSegmenter::new();
        let mut chunks = speak(&mut seg, 90 * 16_000 / 512);
        pause(&mut seg, SILENCE_FRAMES_TO_END as usize);
        match seg.push_frame(&frame(0.0), 0.1) {
            FrameOutcome::SpeechEnded(last) => chunks.push(last),
            _ => panic!("expected SpeechEnded"),
        }
        assert!(chunks.len() >= 3, "90 s doivent donner 3 morceaux ou plus");
        for c in &chunks {
            assert!(c.len() < WINDOW, "morceau de {} échantillons >= 30 s", c.len());
        }
    }

    #[test]
    fn a_forced_cut_lands_in_the_last_pause() {
        let mut seg = VadSegmenter::new();
        let before = 20 * 16_000 / 512; // ~20 s, au-dessus de MIN_CHUNK_SAMPLES
        speak(&mut seg, before);
        pause(&mut seg, 2); // une respiration : la coupe doit tomber ici
        let cut_at = (before + 2) * 512;
        let chunks = speak(&mut seg, FRAMES_TO_CEILING);
        assert_eq!(chunks[0].len(), cut_at, "la coupe doit suivre la dernière pause");
    }

    #[test]
    fn a_forced_cut_with_no_pause_carries_the_overlap_forward() {
        // Sans pause, le mot coupé doit se retrouver entier dans le morceau suivant.
        let mut seg = VadSegmenter::new();
        let chunks = speak(&mut seg, FRAMES_TO_CEILING);
        let emitted = chunks[0].len();
        pause(&mut seg, SILENCE_FRAMES_TO_END as usize);
        match seg.push_frame(&frame(0.0), 0.1) {
            FrameOutcome::SpeechEnded(rest) => {
                let kept = rest.len() - 512 * (SILENCE_FRAMES_TO_END as usize + 1);
                assert_eq!(kept, HARD_CUT_OVERLAP_SAMPLES);
                assert_eq!(emitted + kept, FRAMES_TO_CEILING * 512);
            }
            _ => panic!("expected SpeechEnded"),
        }
    }

    #[test]
    fn the_tail_of_a_long_turn_is_never_discarded() {
        // Après une coupe forcée, la personne dit deux mots et se tait. Ce reste est court,
        // mais le rejeter perdrait aussi tout le texte retenu pour le tour.
        let mut seg = VadSegmenter::new();
        speak(&mut seg, FRAMES_TO_CEILING);
        speak(&mut seg, 1);
        pause(&mut seg, SILENCE_FRAMES_TO_END as usize);
        assert!(matches!(
            seg.push_frame(&frame(0.0), 0.1),
            FrameOutcome::SpeechEnded(_)
        ));
    }

    #[test]
    fn a_short_blip_after_a_finished_long_turn_is_discarded_again() {
        let mut seg = VadSegmenter::new();
        speak(&mut seg, FRAMES_TO_CEILING);
        pause(&mut seg, SILENCE_FRAMES_TO_END as usize);
        seg.push_frame(&frame(0.0), 0.1); // ferme le tour, remet emitted_partial à false
        assert!(matches!(
            utterance(&mut seg, 1),
            FrameOutcome::SpeechDiscarded { .. }
        ));
    }

    #[test]
    fn the_segment_carries_the_audio_before_the_first_word() {
        let mut seg = VadSegmenter::new();
        // Du bruit de pièce avant le mot : Silero le classe silence, mais Whisper en a besoin
        // pour ne pas manger l'attaque. Trois fois la limite, pour vérifier qu'elle tient.
        for _ in 0..PREROLL_FRAMES * 3 {
            assert!(matches!(seg.push_frame(&frame(0.25), 0.1), FrameOutcome::Idle));
        }
        match utterance(&mut seg, MIN_SPEECH_FRAMES) {
            FrameOutcome::SpeechEnded(segment) => {
                assert_eq!(
                    segment.len(),
                    PREROLL_SAMPLES
                        + 512
                            * (MIN_SPEECH_FRAMES as usize + SILENCE_FRAMES_TO_END as usize + 1)
                );
                assert!(
                    segment[..PREROLL_SAMPLES].iter().all(|&v| v == 0.25),
                    "le segment doit commencer par l'audio d'avant le premier mot"
                );
                assert_eq!(segment[PREROLL_SAMPLES], 1.0, "puis la parole");
            }
            _ => panic!("expected SpeechEnded"),
        }
    }

    #[test]
    fn the_preroll_does_not_rescue_a_burst_too_short_to_be_a_word() {
        // Le pre-roll allonge le segment mais n'est pas de la parole : il ne doit pas
        // faire passer une toux au-dessus de MIN_SPEECH_FRAMES.
        let mut seg = VadSegmenter::new();
        for _ in 0..PREROLL_FRAMES {
            seg.push_frame(&frame(0.25), 0.1);
        }
        assert!(matches!(
            utterance(&mut seg, MIN_SPEECH_FRAMES - 1),
            FrameOutcome::SpeechDiscarded { .. }
        ));
    }

    #[test]
    fn a_finished_turn_does_not_leak_into_the_next_preroll() {
        let mut seg = VadSegmenter::new();
        for _ in 0..PREROLL_FRAMES {
            seg.push_frame(&frame(0.25), 0.1);
        }
        assert!(matches!(
            utterance(&mut seg, MIN_SPEECH_FRAMES),
            FrameOutcome::SpeechEnded(_)
        ));
        // Deux trames de silence seulement avant le tour suivant : le pre-roll ne porte
        // que celles-là, jamais de l'audio déjà transcrit dans le tour précédent.
        seg.push_frame(&frame(0.5), 0.1);
        seg.push_frame(&frame(0.5), 0.1);
        match utterance(&mut seg, MIN_SPEECH_FRAMES) {
            FrameOutcome::SpeechEnded(segment) => {
                assert_eq!(
                    segment.len(),
                    2 * 512
                        + 512
                            * (MIN_SPEECH_FRAMES as usize + SILENCE_FRAMES_TO_END as usize + 1)
                );
                assert!(segment[..1024].iter().all(|&v| v == 0.5));
            }
            _ => panic!("expected SpeechEnded"),
        }
    }

    /// Pushes `n` silent frames and returns the drafts that came out.
    fn drafts(seg: &mut VadSegmenter, n: u32) -> Vec<Vec<f32>> {
        (0..n)
            .filter_map(|_| match seg.push_frame(&frame(0.0), 0.1) {
                FrameOutcome::SpeechPaused(audio) => Some(audio),
                _ => None,
            })
            .collect()
    }

    #[test]
    fn a_pause_gives_one_draft_with_the_turn_so_far() {
        let mut seg = VadSegmenter::new();
        speak(&mut seg, MIN_SPEECH_FRAMES as usize);
        assert!(drafts(&mut seg, DEFAULT_DRAFT_SILENCE_FRAMES - 1).is_empty());
        let first = drafts(&mut seg, 1);
        assert_eq!(first.len(), 1);
        assert_eq!(
            first[0].len(),
            512 * (MIN_SPEECH_FRAMES + SILENCE_FRAMES_TO_END + 1) as usize
        );
        let rest = SILENCE_FRAMES_TO_END - DEFAULT_DRAFT_SILENCE_FRAMES;
        assert!(drafts(&mut seg, rest).is_empty(), "one draft for each pause");
    }

    #[test]
    fn a_cough_gives_no_draft() {
        let mut seg = VadSegmenter::new();
        speak(&mut seg, MIN_SPEECH_FRAMES as usize - 1);
        assert!(drafts(&mut seg, SILENCE_FRAMES_TO_END).is_empty());
    }

    #[test]
    fn speech_after_a_pause_gives_a_second_draft() {
        let mut seg = VadSegmenter::new();
        speak(&mut seg, MIN_SPEECH_FRAMES as usize);
        let first = drafts(&mut seg, DEFAULT_DRAFT_SILENCE_FRAMES);
        speak(&mut seg, 3);
        let second = drafts(&mut seg, DEFAULT_DRAFT_SILENCE_FRAMES);
        assert_eq!((first.len(), second.len()), (1, 1));
        assert!(second[0].len() > first[0].len());
        // The real audio of the first draft, without its added zeros.
        let real = 512 * (MIN_SPEECH_FRAMES + DEFAULT_DRAFT_SILENCE_FRAMES) as usize;
        assert_eq!(second[0][..real], first[0][..real]);
    }

    #[test]
    fn a_draft_is_as_long_as_the_final_segment_when_no_speech_follows() {
        let mut seg = VadSegmenter::new();
        speak(&mut seg, MIN_SPEECH_FRAMES as usize);
        // Room tone, not zeros: it tells the real tail from the added silence.
        let mut draft = None;
        let mut last = None;
        for _ in 0..=SILENCE_FRAMES_TO_END {
            match seg.push_frame(&frame(0.25), 0.1) {
                FrameOutcome::SpeechPaused(audio) => draft = Some(audio),
                FrameOutcome::SpeechEnded(segment) => last = Some(segment),
                _ => {}
            }
        }
        let (draft, last) = (draft.expect("a draft"), last.expect("a final segment"));
        assert_eq!(draft.len(), last.len());
        let real = 512 * (MIN_SPEECH_FRAMES + DEFAULT_DRAFT_SILENCE_FRAMES) as usize;
        assert_eq!(draft[..real], last[..real]);
        assert!(draft[real..].iter().all(|&s| s == 0.0), "added tail: digital silence");
        assert!(last[real..].iter().all(|&s| s == 0.25), "final segment: real audio only");
    }

    #[test]
    fn drafts_do_not_change_the_final_segment() {
        let run = |mut seg: VadSegmenter| {
            speak(&mut seg, MIN_SPEECH_FRAMES as usize);
            pause(&mut seg, DEFAULT_DRAFT_SILENCE_FRAMES as usize + 2);
            match utterance(&mut seg, MIN_SPEECH_FRAMES) {
                FrameOutcome::SpeechEnded(segment) => segment,
                _ => panic!("expected SpeechEnded"),
            }
        };
        let with = run(VadSegmenter::new());
        let without = run(VadSegmenter::new().draft_after(0));
        let bits = |v: &[f32]| v.iter().map(|s| s.to_bits()).collect::<Vec<_>>();
        assert_eq!(bits(&with), bits(&without));
    }

    #[test]
    fn zero_disables_the_drafts() {
        let mut seg = VadSegmenter::new().draft_after(0);
        speak(&mut seg, MIN_SPEECH_FRAMES as usize);
        assert!(drafts(&mut seg, SILENCE_FRAMES_TO_END).is_empty());
    }

    #[test]
    fn a_short_tail_after_a_forced_cut_still_gives_a_draft() {
        let mut seg = VadSegmenter::new();
        speak(&mut seg, FRAMES_TO_CEILING);
        speak(&mut seg, 1);
        let out = drafts(&mut seg, DEFAULT_DRAFT_SILENCE_FRAMES);
        assert_eq!(out.len(), 1);
        // Only the audio after the cut: the text of the first chunk is already held.
        assert_eq!(
            out[0].len(),
            HARD_CUT_OVERLAP_SAMPLES + 512 * (1 + SILENCE_FRAMES_TO_END as usize + 1)
        );
    }

    #[test]
    fn the_draft_delay_stays_below_the_end_of_the_turn() {
        assert_eq!(draft_silence_frames(None), DEFAULT_DRAFT_SILENCE_FRAMES);
        assert_eq!(draft_silence_frames(Some("192")), 6);
        assert_eq!(draft_silence_frames(Some("1")), 1);
        assert_eq!(draft_silence_frames(Some("0")), 0);
        assert_eq!(draft_silence_frames(Some("5000")), SILENCE_FRAMES_TO_END - 1);
        assert_eq!(draft_silence_frames(Some("abc")), DEFAULT_DRAFT_SILENCE_FRAMES);
    }

    #[test]
    fn independent_instances_do_not_share_state() {
        let mut a = VadSegmenter::new();
        let mut b = VadSegmenter::new();
        assert!(matches!(a.push_frame(&frame(1.0), 0.9), FrameOutcome::SpeechStarted));
        assert!(matches!(b.push_frame(&frame(0.0), 0.1), FrameOutcome::Idle));
    }
}
