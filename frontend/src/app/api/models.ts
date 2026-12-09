// The broker API's JSON, as it arrives. Field names are the server's (snake_case) on purpose:
// there is no mapping layer to keep in step with the backend.

export type Priority = 'high' | 'normal' | 'low';
export type JobStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled';

export interface Job {
  id: number;
  team: string;
  gpus: number;
  estimated_minutes: number;
  priority: Priority;
  status: JobStatus;
  node_id: string | null;
  submitted_at: string;
  started_at: string | null;
  finished_at: string | null;
  /** Times the job lost its node and went back to the queue. */
  interruptions: number;
}

export interface JobPage {
  items: Job[];
  total: number;
}

export interface NewJob {
  team: string;
  gpus: number;
  estimated_minutes: number;
  priority: Priority;
}

export interface FleetNode {
  id: string;
  type: string;
  team: string;
  gpus: number;
  used_gpus: number;
  price_per_hour: number;
  interruptible: boolean;
  status: 'launching' | 'ready' | 'terminated';
  /** The provider is about to take the node back. */
  draining: boolean;
  launched_at: string;
  ready_at: string | null;
  idle_since: string | null;
  terminated_at: string | null;
  end_reason: string | null;
}

export interface TeamCost {
  team: string;
  gpu_hours: number;
  usage_cost: number;
  idle_cost: number;
  total_cost: number;
}

export interface CostReport {
  from: string | null;
  to: string | null;
  teams: TeamCost[];
  total: TeamCost;
}

export interface Stats {
  now: string;
  max_nodes: number;
  jobs: Record<JobStatus, number>;
  longest_wait_seconds: number;
  launch_backoff: Record<string, string>;
}

export interface Clock {
  now: string;
}
