export interface Actor { id: string; name: string; role: 'guest' | 'member' | 'admin'; csrf: string }
export interface Workflow {
  id: string; name: string; mode: 't2v' | 'i2v' | 'r2v' | 'image_upscale' | 'video_upscale'; duration: number; aspect_ratio: string;
  fps: number; megapixels: number; steps: number; turbo: boolean
  upscale?: number; input_long_edge?: number
  max_output_long_edge?: number
  max_reference_images?: number; min_reference_images?: number
  parameter_options: { aspect_ratio?: string[]; megapixels?: number[]; duration?: number[]; upscale?: number[] }
}
export interface Artifact {
  id: string; name: string; mime: string; size: number; sha256: string;
  expires_at: number; availability: string; kind?: string
  media_info?: { width?: number; height?: number; duration?: number; has_audio?: boolean; role?: string }
}
export interface Job {
  id: string; workflow_id: string; prompt: string; seed: string | null;
  aspect_ratio: string; megapixels: number; duration: number;
  upscale?: number;
  reference_count?: number;
  status: string; phase: string; priority: number; revision: number; mine: boolean; queue_tier: Actor['role'];
  queue_position: number | null; progress: { value?: number; max?: number };
  created_at: number; started_at: number | null; finished_at: number | null;
  cancel_requested: boolean; artifacts: Artifact[]; error: string | null
}
export interface PlatformStatus {
  worker_online: boolean; worker_state: string; queued: number; running: number;
  recovering: number; paused: boolean; dispatch_closed: boolean; retention_days: number; admin_configured: boolean
}
export interface SignalMessage {
  type: string; transfer_id?: string; generation?: number; sdp?: string; message?: string
}
export interface FileHandle {
  createWritable(): Promise<{write(data: Uint8Array): Promise<void>; close(): Promise<void>; abort(): Promise<void>}>
  getFile(): Promise<File>
}
export type PickerWindow = Window & { showSaveFilePicker?: (options: unknown) => Promise<FileHandle> }
