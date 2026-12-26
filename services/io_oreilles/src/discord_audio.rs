//! Per-speaker VAD pipeline for Discord voice (`--discord` mode): each speaker gets
//! its own resampler + Silero stream state + `VadSegmenter`, so one person going
//! quiet never cuts off another person mid-sentence. The Silero `Session` (the
//! loaded ONNX model) is reused across all speakers — only `StreamState` is
//! per-speaker — since `Session::infer_chunk` takes the stream state externally.

use rubato::{
    Resampler, SincFixedIn, SincInterpolationParameters, SincInterpolationType, WindowFunction,
};
use serde::Deserialize;
use silero::{SampleRate, Session, StreamState};

use crate::segmenter::{FrameOutcome, SegmentKind, VadSegmenter};

const TARGET_SAMPLE_RATE: f64 = 16_000.0;
const SOURCE_SAMPLE_RATE: f64 = 48_000.0;

#[derive(Deserialize)]
pub struct DiscordVoiceFrame {
    pub speaker_id: String,
    pub speaker_name: String,
    pub pcm: String, // base64, s16le, 48kHz, stereo
}

/// Downmix interleaved 48kHz stereo s16le PCM to mono f32 samples in [-1, 1].
pub fn stereo_i16_to_mono_f32(pcm: &[u8]) -> Vec<f32> {
    pcm.chunks_exact(4)
        .map(|frame| {
            let l = i16::from_le_bytes([frame[0], frame[1]]) as f32;
            let r = i16::from_le_bytes([frame[2], frame[3]]) as f32;
            (l + r) / 2.0 / 32768.0
        })
        .collect()
}

fn new_resampler() -> Result<SincFixedIn<f32>, rubato::ResamplerConstructionError> {
    let params = SincInterpolationParameters {
        sinc_len: 256,
        f_cutoff: 0.95,
        interpolation: SincInterpolationType::Linear,
        oversampling_factor: 256,
        window: WindowFunction::BlackmanHarris2,
    };
    SincFixedIn::<f32>::new(TARGET_SAMPLE_RATE / SOURCE_SAMPLE_RATE, 2.0, params, 1024, 1)
}

pub struct SpeakerPipeline {
    resampler: SincFixedIn<f32>,
    internal_buf: Vec<f32>,
    vad_buf: Vec<f32>,
    stream_state: StreamState,
    segmenter: VadSegmenter,
}

impl SpeakerPipeline {
    /// Fails only on an invalid resampler ratio. It is a constant here, so a failure is a
    /// start-up fault, not something that appears on the tenth speaker. The caller stops the
    /// service with the cause: a panic inside the Discord thread left the service deaf.
    pub fn new() -> Result<Self, rubato::ResamplerConstructionError> {
        Ok(Self {
            resampler: new_resampler()?,
            internal_buf: Vec::new(),
            vad_buf: Vec::new(),
            stream_state: StreamState::new(SampleRate::Rate16k),
            segmenter: VadSegmenter::new(),
        })
    }

    /// Change the pause length that gives a draft (see `segmenter::draft_silence_frames`).
    pub fn draft_after(mut self, silence_frames: u32) -> Self {
        self.segmenter = self.segmenter.draft_after(silence_frames);
        self
    }

    /// Feed a chunk of mono 48kHz samples. Returns `true` when the speech of this speaker
    /// became confirmed during the call (see `FrameOutcome::SpeechConfirmed`), and any audio
    /// chunks (16kHz f32) that came out (normally 0 or 1 per call), each with its `SegmentKind`:
    /// a draft during a pause, a forced cut in the middle of a long turn, or the end of the turn.
    pub fn push_mono_48k(
        &mut self,
        session: &mut Session,
        samples: &[f32],
    ) -> (bool, Vec<(Vec<f32>, SegmentKind)>) {
        self.internal_buf.extend_from_slice(samples);
        let mut confirmed = false;
        let mut ended = Vec::new();

        let mut required_in = self.resampler.input_frames_next();
        while self.internal_buf.len() >= required_in {
            let to_process: Vec<f32> = self.internal_buf.drain(0..required_in).collect();
            match self.resampler.process(&[to_process], None) {
                // Un canal exactement, fixé à la construction (cf. `new_resampler`).
                Ok(mut out) => match out.pop() {
                    Some(channel) => self.vad_buf.extend(channel),
                    None => crate::fatal("rééchantillonnage Discord", "aucun canal en sortie"),
                },
                Err(e) => tracing::error!("Per-speaker resampling error: {}", e),
            }
            required_in = self.resampler.input_frames_next();
        }

        while self.vad_buf.len() >= 512 {
            let frame: Vec<f32> = self.vad_buf.drain(0..512).collect();
            match session.infer_chunk(&mut self.stream_state, &frame) {
                Ok(prob) => match self.segmenter.push_frame(&frame, prob) {
                    FrameOutcome::SpeechConfirmed => confirmed = true,
                    FrameOutcome::SpeechEnded(segment) => ended.push((segment, SegmentKind::Final)),
                    FrameOutcome::SpeechContinues(chunk) => ended.push((chunk, SegmentKind::Partial)),
                    FrameOutcome::SpeechPaused(audio) => ended.push((audio, SegmentKind::Draft)),
                    FrameOutcome::SpeechDiscarded { speech_frames } => tracing::info!(
                        "Speech discarded: only {} speech frame(s) (~{} ms), below the minimum.",
                        speech_frames,
                        speech_frames * 32
                    ),
                    _ => {}
                },
                Err(e) => tracing::error!("Discord-speaker VAD error: {:?}", e),
            }
        }

        (confirmed, ended)
    }

    /// Closes the open turn of a speaker whose frames stopped: the member left the channel, or
    /// the bot left it. `SilenceGeneratorSink` sends silence only while the member is present, so
    /// without this the turn never gets its silence tail and its text stays held for ever.
    /// The silence goes straight to the segmenter: Silero has nothing to score in it.
    /// Returns the last segment of the turn, or `None` when no turn was open (or it was a cough).
    pub fn flush(&mut self) -> Option<Vec<f32>> {
        let silence = [0.0_f32; 512];
        for _ in 0..=crate::segmenter::SILENCE_FRAMES_TO_END {
            match self.segmenter.push_frame(&silence, 0.0) {
                FrameOutcome::SpeechEnded(segment) => return Some(segment),
                FrameOutcome::Idle | FrameOutcome::SpeechDiscarded { .. } => return None,
                _ => {}
            }
        }
        None
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn speak(p: &mut SpeakerPipeline, frames: usize) {
        for _ in 0..frames {
            p.segmenter.push_frame(&[0.5; 512], 0.9);
        }
    }

    #[test]
    fn flush_closes_the_turn_of_a_speaker_who_left() {
        let mut p = SpeakerPipeline::new().unwrap();
        speak(&mut p, 13);
        assert!(p.flush().is_some(), "the open turn must come out");
        assert!(p.flush().is_none(), "a closed turn gives nothing more");
    }

    #[test]
    fn flush_of_a_silent_speaker_gives_nothing() {
        let mut p = SpeakerPipeline::new().unwrap();
        assert!(p.flush().is_none());
    }

    #[test]
    fn flush_still_discards_a_cough() {
        let mut p = SpeakerPipeline::new().unwrap();
        speak(&mut p, 1);
        assert!(p.flush().is_none());
    }

    #[test]
    fn flush_gives_the_same_segment_with_and_without_drafts() {
        let mut with = SpeakerPipeline::new().unwrap();
        let mut without = SpeakerPipeline::new().unwrap().draft_after(0);
        speak(&mut with, 13);
        speak(&mut without, 13);
        assert_eq!(with.flush(), without.flush());
    }

    #[test]
    fn draft_after_reaches_the_segmenter() {
        let mut p = SpeakerPipeline::new().unwrap().draft_after(1);
        speak(&mut p, 13);
        assert!(matches!(
            p.segmenter.push_frame(&[0.0; 512], 0.0),
            FrameOutcome::SpeechPaused(_)
        ));
    }

    #[test]
    fn downmixes_stereo_silence_to_zero() {
        let pcm = vec![0u8; 16]; // 4 stereo frames of silence
        assert_eq!(stereo_i16_to_mono_f32(&pcm), vec![0.0; 4]);
    }

    #[test]
    fn downmixes_stereo_full_scale_and_averages_channels() {
        let mut pcm = Vec::new();
        pcm.extend_from_slice(&i16::MAX.to_le_bytes()); // left, full scale
        pcm.extend_from_slice(&0i16.to_le_bytes()); // right, silence
        let mono = stereo_i16_to_mono_f32(&pcm);
        assert_eq!(mono.len(), 1);
        assert!((mono[0] - 0.5).abs() < 0.001);
    }
}
