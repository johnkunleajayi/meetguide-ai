import type { UnderstandingSnapshot } from "./understanding";
import { invoke } from "@tauri-apps/api/core";
export type TranscriptSource = "system" | "microphone";
export interface TranscriptEntry { id: number; source: TranscriptSource; text: string; finalText: boolean; interrupted: boolean; offsetMs: number }
export interface TranscriptionStream { source: TranscriptSource; state: string; message: string | null; droppedChunks: number }
export interface TranscriptSnapshot { version: number; sessionId: number; entries: TranscriptEntry[]; streams: TranscriptionStream[]; trimmed: number; understanding: UnderstandingSnapshot }
export const readTranscript = (after: number) => invoke<TranscriptSnapshot | null>("transcription_status", { after });
export const sourceLabel = (source: TranscriptSource) => source === "system" ? "Them" : "You";

// Connection state and current interim text are distinct from local capture activity.
export function transcriptionActivity(snapshot: TranscriptSnapshot | null): string {
  const streams = snapshot?.streams ?? [];
  if (!streams.length) return "Checking transcription connection…";
  if (streams.some(stream => stream.state === "error")) return "Transcription interrupted";
  if (streams.some(stream => ["reconnecting", "renewing"].includes(stream.state))) return "Reconnecting transcription…";
  if (streams.some(stream => stream.state === "connecting")) return "Connecting transcription…";
  if (streams.some(stream => ["stopped", "idle"].includes(stream.state))) return "Transcription stopped";
  if (!streams.every(stream => stream.state === "streaming")) return "Checking transcription connection…";
  if (streams.some(stream => {
    const latest = snapshot?.entries.filter(entry => entry.source === stream.source).at(-1);
    return latest && !latest.finalText && !latest.interrupted;
  })) return "Receiving transcription";
  return "Waiting for the next question.";
}
