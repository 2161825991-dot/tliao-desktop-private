export type AgentStatus =
  | "online"
  | "offline"
  | "suspected"
  | "paused"
  | "unknown";

export interface Room {
  id: string;
  title: string;
  status: string;
  participants: string[];
  archived_at: string | null;
  created_at: string;
  updated_at: string;
  last_message_preview?: string;
  unread_count?: number;
}

export interface ChatMessage {
  message_id: string;
  room_id: string;
  sender: string;
  to_agent?: string;
  type: string;
  content: string;
  status: string;
  created_at: string;
  client_message_id?: string;
}

export interface Agent {
  id: string;
  name?: string;
  role?: string;
  status: AgentStatus | string;
  enabled: boolean | number;
  approval_status?: string;
  last_seen_at?: string;
  connector_version?: string;
}

export interface Device {
  device_id: string;
  display_name: string;
  type: "mobile" | "hub" | string;
  active: boolean;
  created_at: string;
}

export interface RelayEvent {
  relay_seq: number;
  envelope_id: string;
  kind: "command" | "event" | "snapshot";
  ciphertext: string;
  created_at: string;
}

export interface Bootstrap {
  latest_seq: number;
  snapshot?: string;
  rooms: Room[];
  agents: Agent[];
}

export interface TokenBundle {
  access_token: string;
  refresh_token: string;
  access_expires_in: number;
  refresh_expires_in?: number;
}

export interface PairingClaimResult {
  pairing_id: string;
  comparison_code: string;
  status: "pending_confirmation" | "active";
  workspace_id: string;
  hub_device_id: string;
}

export interface PushTokenRegistration {
  provider: "apns" | "getui" | "huawei" | "xiaomi" | "oppo" | "vivo";
  token: string;
  device_id: string;
  device_counter: number;
}

export interface Page<T> {
  items: T[];
  has_more: boolean;
  next_cursor?: string;
}
