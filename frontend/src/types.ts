export type Role = "producer" | "reporter" | "host" | "director" | "operator" | "safety";

export interface User {
  id: string;
  name: string;
  role: Role;
  title: string;
  token: string;
}

export interface ReadinessReason {
  code: string;
  message: string;
  detail?: string;
}

export interface Readiness {
  ready: boolean;
  blocked: boolean;
  reasons: ReadinessReason[];
}

export interface OutlinePoint {
  key: string;
  label: string;
  sec: number;
}

export interface OutlineChange {
  key: string;
  label: string;
  old_sec: number;
  new_sec: number;
  removed: boolean;
  delta_sec: number;
}

export interface Segment {
  id: string;
  seq: number;
  title: string;
  kind: string;
  owner_id: string;
  host_id: string;
  expected_sec: number;
  duration_sec: number;
  min_sec: number;
  can_withdraw: boolean;
  must_play: boolean;
  compressible: boolean;
  baseline_start_sec: number;
  baseline_end_sec: number;
  status: "planned" | "airing" | "aired" | "withdrawn";
  script_status: "draft" | "submitted" | "returned";
  script_text: string;
  script_version: number;
  script_submitted_sec: number | null;
  script_late: boolean;
  audio_ready: boolean;
  outline_status: "pending" | "confirmed" | "needs_reconfirm";
  outline_text: string;
  outline_points: OutlinePoint[];
  outline_diff: OutlineChange[];
  outline_version: number;
  outline_note: string | null;
  outline_confirmed_by: string | null;
  withdrawal_reason: string | null;
  disposition: string | null;
  unplayed_reason: string | null;
  note: string | null;
  plan_start_sec?: number;
  plan_end_sec?: number;
  readiness: Readiness;
  outline_duration_sec: number;
  actual_start_sec?: number;
}

export interface Fact {
  id: number;
  segment_id: string;
  title: string;
  kind: string;
  seq: number;
  owner_name: string | null;
  plan_start_sec: number;
  plan_end_sec: number;
  actual_start_sec: number | null;
  actual_end_sec: number | null;
  script_snapshot: string;
  script_version: number;
  outline_snapshot: string;
  outline_version: number;
  started_by: string | null;
  stopped_by: string | null;
  note: string | null;
}

export interface EventItem {
  id: number;
  at_sec: number;
  actor_name: string | null;
  type: string;
  segment_id: string | null;
  message: string;
  detail?: unknown;
}

export interface Todo {
  id: number;
  text: string;
  segment_id: string | null;
  segment_title: string | null;
  created_by: string | null;
  creator_name: string | null;
  created_at_sec: number;
  status: "open" | "done";
  auto: number;
}

export interface Approval {
  id: number;
  mode: "compress" | "withdraw" | "manual" | "override";
  approved_by: string;
  at_sec: number;
  available_sec: number;
  summary: Record<string, unknown>;
  items: any[];
  note: string | null;
}

export interface ProposalItem {
  id: string;
  title: string;
  from_sec: number;
  to_sec: number;
  cut_sec: number;
  changes: OutlineChange[];
  outline_change_count: number;
  points_sum_before: number;
  points_sum_after: number;
  leftover_sec: number;
  preserved_full?: boolean;
  must_play?: boolean;
  plan_start_sec?: number;
  plan_end_sec?: number;
}

export interface Proposal {
  mode: "compress";
  feasible: boolean;
  reason: string | null;
  needed_sec?: number;
  remaining_sec?: number;
  total_after_sec?: number;
  gap_after_sec?: number;
  items: ProposalItem[];
  outline_change_count: number;
  present_count: number;
  withdrawn_count: number;
  summary?: string;
  schedule?: { id: string; title: string; duration_sec: number; plan_start_sec: number; plan_end_sec: number }[];
}

export interface Recovery {
  now_sec: number;
  remaining_sec: number;
  hardpoint_sec: number;
  total_sec: number;
  gap_sec: number;
  must_min_sec: number;
  unrecoverable: boolean;
  unrecoverable_reason: string | null;
  withdraw_candidates: {
    id: string; title: string; duration_sec: number; can_withdraw: boolean; must_play: boolean;
  }[];
  compressible_candidates: {
    id: string; title: string; duration_sec: number; min_sec: number; expected_sec: number; slack_sec: number;
  }[];
  proposal: Proposal;
  mode_note: string;
}

export interface Program {
  id: string;
  title: string;
  subtitle: string;
  air_date: string;
  hardpoint_label: string;
  hardpoint_sec: number;
  clock_sec: number;
  clock_running: boolean;
  clock_real_ms: number;
  now_sec: number;
  plan_anchor_sec: number;
  remaining_sec: number;
  state_version: number;
  override_requested: number;
  override_reason: string | null;
  override_by: string | null;
  override_at_sec: number | null;
}

export interface AppState {
  program: Program;
  user: User;
  role_label: string;
  segments: Segment[];
  schedule: Segment[];
  current: Segment | null;
  next: Segment | null;
  facts: Fact[];
  events: EventItem[];
  todos: Todo[];
  approvals: Approval[];
  recovery: Recovery;
  elapsed_live_sec: number | null;
  hotline: HotlineState;
}

// ---------------------------------------------------------------- hotline
export type CallStatus = "queued" | "connected" | "disconnected" | "rejected" | "ended";
export type SegmentDisposition =
  | "pending" | "aired" | "cut" | "exposed" | "dropped" | "filler" | "host_live";

export interface HotlineCall {
  id: string;
  call_no: string;
  display_name: string;
  topic: string;
  contact_real: string | null;
  consent: number;
  consent_at_sec: number | null;
  consent_withdrawn: number;
  withdrawn_at_sec: number | null;
  status: CallStatus;
  registered_by: string;
  registered_at_sec: number;
  connected_at_sec: number | null;
  disconnected_at_sec: number | null;
  end_reason: string | null;
  note: string | null;
}

export interface HotlineSegment {
  id: number;
  call_id: string | null;
  call_no: string;
  source: "caller" | "host" | "filler";
  origin_sec: number;
  text: string;
  flagged: number;
  cut: number;
  released_sec: number | null;
  disposition: SegmentDisposition;
  exposed_at_sec: number | null;
  resolved_at_sec: number | null;
  note: string | null;
}

export interface RawPathItem {
  origin_sec: number;
  call_no: string;
  text: string;
  disposition: SegmentDisposition;
  flagged: boolean;
  release_at_sec: number;
}

export interface ChannelItem {
  at_sec: number;
  call_no: string;
  origin_sec: number;
  text: string;
  kind: "caller" | "host" | "filler";
}

export interface ReviewItem {
  segment_id: number;
  call_no: string;
  origin_sec: number;
  text: string;
  flagged: boolean;
  released_sec: number | null;
  disposition: SegmentDisposition;
  disposition_cn: string;
  exposed_at_sec: number | null;
}

export interface HotlineReview {
  delay_sec: number;
  architecture: "split" | "whole";
  architecture_note: string;
  counts: Partial<Record<SegmentDisposition, number>>;
  caller_total: number;
  caller_aired: number;
  caller_cut: number;
  caller_exposed: number;
  caller_not_played: number;
  filler_played: number;
  host_segments: number;
  host_wait_sec: number;
  program_delay_sec: number;
  legal_host_content_lost_sec: number;
  items: ReviewItem[];
}

export interface HotlineAction {
  id: number;
  at_sec: number;
  actor_id: string | null;
  actor_name: string | null;
  type: string;
  call_id: string | null;
  segment_id: number | null;
  message: string;
  detail: unknown;
}

export interface HotlineState {
  now_sec: number;
  clock_running: boolean;
  delay_sec: number;
  architecture: "split" | "whole";
  safety_online: boolean;
  safety_hold: boolean;
  hotline_ended: boolean;
  safety_resume_call_id: string | null;
  safety_resume_confirmed: boolean;
  filler_text: string;
  privileged: boolean;
  connected_call_no: string | null;
  connected_call_id: string | null;
  calls: HotlineCall[];
  buffered: HotlineSegment[];
  raw_path: RawPathItem[];
  monitor_path: ChannelItem[];
  audience_path: ChannelItem[];
  review: HotlineReview;
  actions: HotlineAction[];
}
