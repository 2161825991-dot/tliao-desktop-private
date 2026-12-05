import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";

export type HubPhase =
  | "checking"
  | "starting"
  | "authenticating"
  | "running"
  | "degraded"
  | "restarting"
  | "failed"
  | "stopped";

export interface RuntimeStatus {
  phase: HubPhase;
  hubUrl: string;
  version: string | null;
  pid: number | null;
  ownedByShell: boolean;
  authenticated: boolean;
  agentPlaneEnabled: boolean;
  detail: string;
  checkedAt: number;
}

export interface RuntimeConfig {
  shellVersion: string;
  platform?: string;
  hubUrl: string;
  managementHost: string;
  agentPlaneEnabled: boolean;
  dataDirectory: string;
  logDirectory: string;
  launchAtLogin: boolean;
  onboardingCompleted: boolean;
}

export interface AdminSession {
  session_token: string;
  csrf_token: string;
  session_expires_in: number;
}

export interface UpdateStatus {
  configured: boolean;
  available: boolean;
  currentVersion: string;
  latestVersion: string | null;
  message: string;
}

export const getRuntimeConfig = () =>
  invoke<RuntimeConfig>("get_runtime_config");

export const beginAdminSession = () =>
  invoke<AdminSession>("begin_admin_session");

export const setLaunchAtLogin = (enabled: boolean) =>
  invoke<RuntimeConfig>("set_launch_at_login", { enabled });

export const completeOnboarding = () =>
  invoke<RuntimeConfig>("complete_onboarding");

export const setAgentPlaneEnabled = (enabled: boolean) =>
  invoke<RuntimeStatus>("set_agent_plane_enabled", { enabled });

export const getRuntimeStatus = () =>
  invoke<RuntimeStatus>("get_runtime_status");

export const startHub = () => invoke<RuntimeStatus>("start_hub");

export const restartHub = () => invoke<RuntimeStatus>("restart_hub");

export const hideWindow = () => invoke<void>("hide_window");

export const showWindow = () => invoke<void>("show_window");

export const openLogsDirectory = () => invoke<void>("open_logs_directory");

export const exportDiagnostics = () =>
  invoke<string>("export_diagnostics");

export const checkUpdate = () => invoke<UpdateStatus>("check_update");

export const installUpdate = () => invoke<void>("install_update");

export const notifyNewMessage = (title: string, body: string) =>
  invoke<void>("notify_new_message", { title, body });

export const quitApp = () => invoke<void>("quit_app");

export const listenRuntimeStatus = (
  handler: (status: RuntimeStatus) => void,
): Promise<UnlistenFn> => listen<RuntimeStatus>("hub-status", (event) => handler(event.payload));
