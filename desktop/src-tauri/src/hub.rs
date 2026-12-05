use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine as _};
use fs2::FileExt;
use hmac::{Hmac, Mac};
use rand::{rngs::OsRng, RngCore};
use reqwest::blocking::Client;
use serde::{Deserialize, Serialize};
use sha2::Sha256;
use std::{
    collections::{HashMap, VecDeque},
    fs::{self, File, OpenOptions},
    io::{Read, Write},
    net::{SocketAddr, TcpStream},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

#[cfg(unix)]
use std::os::unix::{fs::PermissionsExt, net::UnixListener, process::CommandExt};
#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const SERVER_FILE: &str = "AgentHubServer.exe";
#[cfg(not(windows))]
const SERVER_FILE: &str = "AgentHubServer";

#[cfg(not(feature = "qa"))]
const HUB_URL: &str = "http://127.0.0.1:8765";
#[cfg(feature = "qa")]
const HUB_URL: &str = "http://127.0.0.1:18765";
#[cfg(not(feature = "qa"))]
const HEALTH_URL: &str = "http://127.0.0.1:8765/healthz";
#[cfg(feature = "qa")]
const HEALTH_URL: &str = "http://127.0.0.1:18765/healthz";
#[cfg(not(feature = "qa"))]
const HUB_PORT: u16 = 8765;
#[cfg(feature = "qa")]
const HUB_PORT: u16 = 18765;
#[cfg(not(feature = "qa"))]
const KEYCHAIN_ADMIN_SERVICE: &str = "local.agenthub.admin-token";
#[cfg(feature = "qa")]
const KEYCHAIN_ADMIN_SERVICE: &str = "local.agenthub.qa.admin-token";
#[cfg(not(feature = "qa"))]
const KEYCHAIN_DEVICE_SERVICE: &str = "local.agenthub.device-secret";
#[cfg(feature = "qa")]
const KEYCHAIN_DEVICE_SERVICE: &str = "local.agenthub.qa.device-secret";
#[cfg(not(feature = "qa"))]
const KEYCHAIN_BACKUP_SERVICE: &str = "local.agenthub.backup-secret";
#[cfg(feature = "qa")]
const KEYCHAIN_BACKUP_SERVICE: &str = "local.agenthub.qa.backup-secret";

#[derive(Clone, Debug)]
pub struct RuntimePaths {
    pub runtime_dir: PathBuf,
    pub data_dir: PathBuf,
    pub log_dir: PathBuf,
    pub backup_dir: PathBuf,
    pub config_dir: PathBuf,
    pub updates_dir: PathBuf,
    pub legacy_data_dir: Option<PathBuf>,
}

impl RuntimePaths {
    pub fn ensure(&self) -> Result<(), String> {
        if let Some(support_dir) = self.data_dir.parent() {
            fs::create_dir_all(support_dir)
                .map_err(|error| format!("无法创建运行目录 {}：{error}", support_dir.display()))?;
            #[cfg(windows)]
            crate::windows::protect_directory(support_dir)?;
            #[cfg(unix)]
            fs::set_permissions(support_dir, fs::Permissions::from_mode(0o700))
                .map_err(|error| format!("无法保护运行目录 {}：{error}", support_dir.display()))?;
        }
        for path in [
            &self.data_dir,
            &self.log_dir,
            &self.backup_dir,
            &self.config_dir,
            &self.updates_dir,
        ] {
            fs::create_dir_all(path)
                .map_err(|error| format!("无法创建运行目录 {}：{error}", path.display()))?;
            #[cfg(windows)]
            crate::windows::protect_directory(path)?;
            #[cfg(unix)]
            fs::set_permissions(path, fs::Permissions::from_mode(0o700))
                .map_err(|error| format!("无法保护运行目录 {}：{error}", path.display()))?;
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RuntimeStatus {
    pub phase: String,
    pub hub_url: String,
    pub version: Option<String>,
    pub pid: Option<u32>,
    pub owned_by_shell: bool,
    pub authenticated: bool,
    pub agent_plane_enabled: bool,
    pub detail: String,
    pub checked_at: u64,
}

impl RuntimeStatus {
    fn new(phase: &str, detail: impl Into<String>, agent_plane_enabled: bool) -> Self {
        Self {
            phase: phase.to_string(),
            hub_url: HUB_URL.to_string(),
            version: None,
            pid: None,
            owned_by_shell: false,
            authenticated: false,
            agent_plane_enabled,
            detail: detail.into(),
            checked_at: now_millis(),
        }
    }
}

#[derive(Debug, Deserialize)]
struct HealthResponse {
    ok: bool,
    hub: Option<String>,
    version: Option<String>,
}

#[derive(Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
struct RuntimeManifest {
    shell_version: String,
    hub_version: String,
    files: HashMap<String, RuntimeManifestFile>,
}

#[derive(Debug, Deserialize)]
struct RuntimeManifestFile {
    sha256: String,
    size: u64,
}

#[derive(Debug, Deserialize)]
struct IdentityProof {
    pid: u32,
    hub_version: String,
    listen_port: u16,
    nonce: String,
    proof: String,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
pub struct AdminSession {
    pub session_token: String,
    pub csrf_token: String,
    pub session_expires_in: u64,
}

struct SecretSet {
    admin_token: String,
    device_secret: String,
    backup_secret: String,
}

pub struct HubSupervisor {
    paths: RuntimePaths,
    child: Option<Child>,
    #[cfg(windows)]
    job: Option<crate::windows::Job>,
    data_lock: Option<File>,
    status: RuntimeStatus,
    restart_times: VecDeque<Instant>,
    expected_hub_version: String,
    agent_plane_enabled: bool,
    mobile_relay_enabled: bool,
    mobile_relay_url: String,
}

impl HubSupervisor {
    pub fn new(
        paths: RuntimePaths,
        shell_version: String,
        agent_plane_enabled: bool,
        mobile_relay_enabled: bool,
        mobile_relay_url: String,
    ) -> Result<Self, String> {
        paths.ensure()?;
        let manifest_path = paths.runtime_dir.join("runtime-manifest.json");
        let manifest: RuntimeManifest =
            serde_json::from_slice(&fs::read(&manifest_path).map_err(|error| {
                format!("无法读取运行时清单 {}：{error}", manifest_path.display())
            })?)
            .map_err(|error| format!("运行时清单格式错误：{error}"))?;
        if manifest.shell_version != shell_version {
            return Err(format!(
                "壳版本与运行时清单不一致：壳 {shell_version}，清单 {}",
                manifest.shell_version
            ));
        }
        #[cfg(windows)]
        if !manifest.files.contains_key(SERVER_FILE) {
            return Err("运行时清单缺少 Windows Hub".into());
        }
        #[cfg(windows)]
        let names: Vec<&str> = manifest.files.keys().map(String::as_str).collect();
        #[cfg(not(windows))]
        let names = vec!["AgentHubServer", "AgentHubSecretStore"];
        for name in names {
            if Path::new(name)
                .components()
                .any(|part| !matches!(part, std::path::Component::Normal(_)))
            {
                return Err("运行时清单包含无效路径".into());
            }
            let path = paths.runtime_dir.join(name);
            if !path.is_file() {
                return Err(format!("App 内缺少固定运行时文件：{}", path.display()));
            }
            let expected = manifest
                .files
                .get(name)
                .ok_or_else(|| format!("运行时清单缺少 {name}"))?;
            let metadata = fs::metadata(&path).map_err(|error| error.to_string())?;
            if metadata.len() != expected.size || sha256_file(&path)? != expected.sha256 {
                return Err(format!("App 内置 {name} 校验失败，请重新安装 t聊"));
            }
        }
        Ok(Self {
            paths,
            child: None,
            #[cfg(windows)]
            job: None,
            data_lock: None,
            status: RuntimeStatus::new("checking", "正在检查本地 Hub", agent_plane_enabled),
            restart_times: VecDeque::new(),
            expected_hub_version: manifest.hub_version,
            agent_plane_enabled,
            mobile_relay_enabled,
            mobile_relay_url,
        })
    }

    pub fn status(&self) -> RuntimeStatus {
        self.status.clone()
    }

    pub fn start_or_attach(&mut self) -> Result<RuntimeStatus, String> {
        self.status =
            RuntimeStatus::new("checking", "正在检查本地管理端口", self.agent_plane_enabled);

        if self.child.is_some() {
            if let Some(version) = self.check_health() {
                let pid = self.child.as_ref().map(Child::id);
                self.status = self.running_status(version, pid, "Hub 已由新版桌面壳认证并托管");
                return Ok(self.status());
            }
        } else if check_any_health().is_some() {
            return self.fail(format!(
                "端口 {HUB_PORT} 已有未通过本次一次性握手的 Hub，t聊拒绝复用。请先退出旧版 t聊或释放端口。"
            ));
        } else if port_is_open(HUB_PORT) {
            return self.fail(format!(
                "端口 {HUB_PORT} 已被其他程序占用，t聊不会连接或终止该程序。请释放端口后重新启动。"
            ));
        }

        self.acquire_data_lock()?;
        self.status = RuntimeStatus::new(
            "starting",
            "正在启动 App 内置 Hub",
            self.agent_plane_enabled,
        );
        let server = self.paths.runtime_dir.join(SERVER_FILE);
        let secrets = load_keychain_secrets(&self.paths.runtime_dir)?;
        let (identity_socket, listener) = create_identity_listener(&self.paths.data_dir)?;
        let bootstrap_secret = random_secret(48);
        let nonce = random_secret(24);

        let log_path = self.paths.log_dir.join("hub-sidecar.log");
        let stdout = open_log(&log_path)?;
        let stderr = stdout.try_clone().map_err(|error| error.to_string())?;
        let agent_host = if self.agent_plane_enabled {
            "auto"
        } else {
            "none"
        };

        let bootstrap = serde_json::json!({
            "admin_token": secrets.admin_token,
            "device_secret": secrets.device_secret,
            "backup_secret": secrets.backup_secret,
            "db_path": self.paths.data_dir.join("agent_hub.db"),
            "backup_dir": self.paths.backup_dir,
            "license_dir": self.paths.config_dir,
            "hub_version": self.expected_hub_version,
            "bootstrap_secret": bootstrap_secret,
            "nonce": nonce,
            "identity_socket": identity_socket,
            "shell_pid": std::process::id(),
        });

        let mut command = Command::new(&server);
        command
            .args([
                "--runtime",
                "asgi",
                "--host",
                "127.0.0.1",
                "--agent-host",
                agent_host,
                "--port",
                &HUB_PORT.to_string(),
                "--desktop-bootstrap-stdin",
            ])
            .current_dir(&self.paths.data_dir)
            .stdin(Stdio::piped())
            .stdout(Stdio::from(stdout))
            .stderr(Stdio::from(stderr));
        if !self.paths.data_dir.join("agent_hub.db").exists() {
            if let Some(legacy) = self
                .paths
                .legacy_data_dir
                .as_ref()
                .filter(|legacy| legacy.join("agent_hub.db").is_file())
            {
                command.arg("--migrate-from").arg(legacy);
            }
        }
        if self.agent_plane_enabled {
            command.env("AGENT_HUB_ALLOW_LAN", "1");
        } else {
            command.env_remove("AGENT_HUB_ALLOW_LAN");
        }
        if self.mobile_relay_enabled {
            command
                .env("AGENT_HUB_RELAY_ENABLED", "1")
                .env("AGENT_HUB_RELAY_URL", &self.mobile_relay_url);
        } else {
            command
                .env_remove("AGENT_HUB_RELAY_ENABLED")
                .env_remove("AGENT_HUB_RELAY_URL");
        }
        #[cfg(unix)]
        unsafe {
            command.pre_exec(|| {
                if libc::setpgid(0, 0) == 0 {
                    Ok(())
                } else {
                    Err(std::io::Error::last_os_error())
                }
            });
        }

        #[cfg(windows)]
        command.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);

        let mut child = command
            .spawn()
            .map_err(|error| format!("无法启动内置 Hub：{error}"))?;
        #[cfg(windows)]
        {
            match crate::windows::Job::attach(&child) {
                Ok(job) => self.job = Some(job),
                Err(error) => {
                    let _ = child.kill();
                    let _ = child.wait();
                    return self.fail(error);
                }
            }
        }
        let pid = child.id();
        let mut stdin = child
            .stdin
            .take()
            .ok_or_else(|| "无法建立 Hub 启动凭据管道".to_string())?;
        let sent = serde_json::to_writer(&mut stdin, &bootstrap)
            .map_err(|error| format!("无法发送 Hub 启动记录：{error}"))
            .and_then(|_| {
                stdin
                    .write_all(b"\n")
                    .and_then(|_| stdin.flush())
                    .map_err(|error| format!("无法完成 Hub 启动握手：{error}"))
            });
        #[cfg(windows)]
        {
            child.stdin = Some(stdin);
        }
        #[cfg(not(windows))]
        drop(stdin);
        self.child = Some(child);
        if let Err(error) = sent {
            self.stop_owned();
            return self.fail(error);
        }

        self.status = RuntimeStatus::new(
            "authenticating",
            "正在验证内置 Hub 身份",
            self.agent_plane_enabled,
        );
        if let Err(error) = verify_identity(
            listener,
            pid,
            &self.expected_hub_version,
            HUB_PORT,
            &nonce,
            &bootstrap_secret,
        ) {
            #[cfg(unix)]
            let _ = fs::remove_file(&identity_socket);
            self.stop_owned();
            return self.fail(error);
        }
        #[cfg(unix)]
        let _ = fs::remove_file(&identity_socket);

        let deadline = Instant::now() + Duration::from_secs(15);
        while Instant::now() < deadline {
            if let Some(version) = self.check_health() {
                self.status = self.running_status(version, Some(pid), "Hub 已认证并在后台运行");
                return Ok(self.status());
            }
            if let Some(child) = self.child.as_mut() {
                if let Ok(Some(exit)) = child.try_wait() {
                    self.child = None;
                    #[cfg(windows)]
                    {
                        self.job = None;
                    }
                    self.data_lock = None;
                    return self.fail(format!("Hub 启动后提前退出：{exit}"));
                }
            }
            thread::sleep(Duration::from_millis(250));
        }

        self.stop_owned();
        self.fail(format!("Hub 启动超时，请查看 {}", log_path.display()))
    }

    pub fn restart(&mut self) -> Result<RuntimeStatus, String> {
        if self.child.is_none() && check_any_health().is_some() {
            return self.fail("端口上的服务不属于当前 t聊 实例，不能由本壳终止".to_string());
        }
        self.status =
            RuntimeStatus::new("restarting", "正在安全重启 Hub", self.agent_plane_enabled);
        self.stop_owned();
        self.record_restart()?;
        self.start_or_attach()
    }

    pub fn begin_admin_session(&self) -> Result<AdminSession, String> {
        if self.child.is_none() || self.check_health().is_none() {
            return Err("Hub 尚未完成身份验证，不能签发管理会话".to_string());
        }
        let admin_token = keychain_secret(&self.paths.runtime_dir, KEYCHAIN_ADMIN_SERVICE, 32)?;
        let response = Client::builder()
            .timeout(Duration::from_secs(3))
            .build()
            .map_err(|error| format!("无法创建管理会话请求：{error}"))?
            .post(format!("{HUB_URL}/admin/v1/session/bootstrap"))
            .header("Authorization", format!("Bearer {admin_token}"))
            .header("Content-Type", "application/json")
            .body("{}")
            .send()
            .map_err(|error| format!("无法连接本地 Hub：{error}"))?;
        if !response.status().is_success() {
            return Err(format!("Hub 拒绝签发管理会话（{}）", response.status()));
        }
        response
            .json::<AdminSession>()
            .map_err(|error| format!("管理会话响应无效：{error}"))
    }

    pub fn set_agent_plane_enabled(&mut self, enabled: bool) -> Result<RuntimeStatus, String> {
        if self.agent_plane_enabled == enabled {
            return Ok(self.status());
        }
        self.agent_plane_enabled = enabled;
        if self.child.is_some() {
            self.status = RuntimeStatus::new(
                "restarting",
                if enabled {
                    "正在开启可信私网 Agent 接入"
                } else {
                    "正在关闭远程 Agent 接入"
                },
                enabled,
            );
            self.stop_owned();
            self.start_or_attach()
        } else {
            self.status.agent_plane_enabled = enabled;
            Ok(self.status())
        }
    }

    pub fn poll(&mut self) -> RuntimeStatus {
        if self.child.is_some() {
            let (process_state, pid) = {
                let child = self.child.as_mut().expect("child checked above");
                (child.try_wait(), child.id())
            };
            match process_state {
                Ok(Some(exit)) => {
                    self.child = None;
                    #[cfg(windows)]
                    {
                        self.job = None;
                    }
                    self.data_lock = None;
                    self.status = RuntimeStatus::new(
                        "degraded",
                        format!("Hub 进程已退出（{exit}），准备自动恢复"),
                        self.agent_plane_enabled,
                    );
                    if self.record_restart().is_ok() {
                        let _ = self.start_or_attach();
                    } else {
                        self.status = RuntimeStatus::new(
                            "failed",
                            "5 分钟内自动恢复已达到 3 次，请检查日志后手动重试",
                            self.agent_plane_enabled,
                        );
                    }
                }
                Ok(None) => {
                    if let Some(version) = self.check_health() {
                        self.status = self.running_status(version, Some(pid), "Hub 正在后台运行");
                    } else {
                        self.status.phase = "degraded".into();
                        self.status.detail = "Hub 进程仍在，健康检查暂时失败".into();
                        self.status.checked_at = now_millis();
                    }
                }
                Err(error) => {
                    self.status.phase = "degraded".into();
                    self.status.detail = format!("无法读取 Hub 进程状态：{error}");
                    self.status.checked_at = now_millis();
                }
            }
        } else if self.status.phase != "failed" && self.status.phase != "stopped" {
            if check_any_health().is_some() {
                self.status = RuntimeStatus::new(
                    "failed",
                    "端口 8765 被未认证服务占用，已停止自动恢复",
                    self.agent_plane_enabled,
                );
            } else {
                self.status = RuntimeStatus::new(
                    "degraded",
                    "Hub 已离线，准备自动恢复",
                    self.agent_plane_enabled,
                );
                if self.record_restart().is_ok() {
                    let _ = self.start_or_attach();
                }
            }
        }
        self.status()
    }

    pub fn stop_owned(&mut self) {
        if let Some(mut child) = self.child.take() {
            graceful_stop(&mut child);
        }
        #[cfg(windows)]
        {
            self.job = None;
        }
        self.data_lock = None;
        self.status = RuntimeStatus::new(
            "stopped",
            "桌面壳托管的 Hub 已停止",
            self.agent_plane_enabled,
        );
    }

    fn check_health(&self) -> Option<String> {
        check_health().and_then(|version| (version == self.expected_hub_version).then_some(version))
    }

    fn acquire_data_lock(&mut self) -> Result<(), String> {
        if self.data_lock.is_some() {
            return Ok(());
        }
        let path = self.paths.data_dir.join("hub-data.lock");
        let file = OpenOptions::new()
            .create(true)
            .read(true)
            .write(true)
            .open(&path)
            .map_err(|error| format!("无法打开 Hub 数据锁：{error}"))?;
        #[cfg(unix)]
        fs::set_permissions(&path, fs::Permissions::from_mode(0o600))
            .map_err(|error| format!("无法保护 Hub 数据锁：{error}"))?;
        file.try_lock_exclusive()
            .map_err(|_| "同一数据目录已由另一个 Hub 使用，已拒绝重复启动".to_string())?;
        self.data_lock = Some(file);
        Ok(())
    }

    fn record_restart(&mut self) -> Result<(), String> {
        let now = Instant::now();
        while self
            .restart_times
            .front()
            .is_some_and(|time| now.duration_since(*time) > Duration::from_secs(300))
        {
            self.restart_times.pop_front();
        }
        if self.restart_times.len() >= 3 {
            return Err("自动恢复次数已用尽".to_string());
        }
        self.restart_times.push_back(now);
        Ok(())
    }

    fn running_status(
        &self,
        version: String,
        pid: Option<u32>,
        detail: impl Into<String>,
    ) -> RuntimeStatus {
        RuntimeStatus {
            phase: "running".into(),
            hub_url: HUB_URL.into(),
            version: Some(version),
            pid,
            owned_by_shell: true,
            authenticated: true,
            agent_plane_enabled: self.agent_plane_enabled,
            detail: detail.into(),
            checked_at: now_millis(),
        }
    }

    fn fail<T>(&mut self, message: String) -> Result<T, String> {
        self.status = RuntimeStatus::new("failed", &message, self.agent_plane_enabled);
        Err(message)
    }
}

fn check_any_health() -> Option<String> {
    check_health()
}

fn port_is_open(port: u16) -> bool {
    TcpStream::connect_timeout(
        &SocketAddr::from(([127, 0, 0, 1], port)),
        Duration::from_millis(250),
    )
    .is_ok()
}

fn check_health() -> Option<String> {
    let client = Client::builder()
        .timeout(Duration::from_millis(1200))
        .build()
        .ok()?;
    let response = client.get(HEALTH_URL).send().ok()?;
    if !response.status().is_success() {
        return None;
    }
    let health: HealthResponse = response.json().ok()?;
    (health.ok && health.hub.as_deref() == Some("agent-hub-local"))
        .then(|| health.version.unwrap_or_else(|| "unknown".into()))
}

fn load_keychain_secrets(runtime_dir: &Path) -> Result<SecretSet, String> {
    Ok(SecretSet {
        admin_token: keychain_secret(runtime_dir, KEYCHAIN_ADMIN_SERVICE, 32)?,
        device_secret: keychain_secret(runtime_dir, KEYCHAIN_DEVICE_SERVICE, 48)?,
        backup_secret: keychain_secret(runtime_dir, KEYCHAIN_BACKUP_SERVICE, 32)?,
    })
}

#[cfg(target_os = "macos")]
fn keychain_secret(runtime_dir: &Path, service: &str, bytes: usize) -> Result<String, String> {
    let helper = runtime_dir.join("AgentHubSecretStore");
    let output = Command::new(&helper)
        .args(["read", service])
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
        .map_err(|error| format!("无法读取 macOS Keychain：{error}"))?;
    if output.status.success() {
        let value = String::from_utf8(output.stdout)
            .map_err(|_| "Keychain 中的凭据编码无效".to_string())?;
        if !value.is_empty() && value.len() <= 4096 {
            return Ok(value);
        }
    } else if output.status.code() != Some(2) {
        return Err(format!(
            "Keychain 辅助程序拒绝访问（代码 {}），请确认 App 完整且已签名",
            output.status.code().unwrap_or(-1)
        ));
    }

    let created = random_secret(bytes);
    let mut child = Command::new(&helper)
        .args(["write", service])
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|error| format!("无法写入 macOS Keychain：{error}"))?;
    child
        .stdin
        .take()
        .ok_or_else(|| "无法建立 Keychain 写入管道".to_string())?
        .write_all(created.as_bytes())
        .map_err(|error| format!("无法发送 Keychain 凭据：{error}"))?;
    let status = child
        .wait()
        .map_err(|error| format!("Keychain 写入等待失败：{error}"))?;
    if !status.success() {
        return Err(format!(
            "Keychain 写入被拒绝（代码 {}）",
            status.code().unwrap_or(-1)
        ));
    }
    Ok(created)
}

#[cfg(windows)]
fn keychain_secret(_runtime_dir: &Path, service: &str, bytes: usize) -> Result<String, String> {
    crate::windows::credential(service, || random_secret(bytes))
}

#[cfg(not(any(target_os = "macos", windows)))]
fn keychain_secret(_runtime_dir: &Path, _service: &str, _bytes: usize) -> Result<String, String> {
    Err("当前构建尚未接入 Windows Credential Manager".to_string())
}

fn random_secret(bytes: usize) -> String {
    let mut value = vec![0_u8; bytes];
    OsRng.fill_bytes(&mut value);
    URL_SAFE_NO_PAD.encode(value)
}

#[cfg(unix)]
fn create_identity_listener(data_dir: &Path) -> Result<(PathBuf, UnixListener), String> {
    let path = data_dir.join(format!("hub-bootstrap-{}.sock", random_secret(8)));
    let listener =
        UnixListener::bind(&path).map_err(|error| format!("无法建立 Hub 身份通道：{error}"))?;
    fs::set_permissions(&path, fs::Permissions::from_mode(0o600))
        .map_err(|error| format!("无法保护 Hub 身份通道：{error}"))?;
    listener
        .set_nonblocking(true)
        .map_err(|error| format!("无法配置 Hub 身份通道：{error}"))?;
    Ok((path, listener))
}

#[cfg(windows)]
fn create_identity_listener(
    _data_dir: &Path,
) -> Result<(PathBuf, crate::windows::IdentityListener), String> {
    crate::windows::IdentityListener::create(&random_secret(24))
}

#[cfg(not(any(unix, windows)))]
fn create_identity_listener(_data_dir: &Path) -> Result<(PathBuf, ()), String> {
    Err("当前平台尚未接入 Named Pipe 身份通道".to_string())
}

#[cfg(unix)]
fn verify_identity(
    listener: UnixListener,
    expected_pid: u32,
    expected_version: &str,
    expected_port: u16,
    nonce: &str,
    secret: &str,
) -> Result<(), String> {
    // A packaged Python sidecar may need a few seconds to unpack and validate
    // a large existing schema. Slow backup/pruning work is deferred by the
    // Hub, while this bounded window still rejects a missing identity proof.
    let deadline = Instant::now() + Duration::from_secs(15);
    let mut stream = loop {
        match listener.accept() {
            Ok((stream, _)) => break stream,
            Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                if Instant::now() >= deadline {
                    return Err("Hub 身份握手超时".to_string());
                }
                thread::sleep(Duration::from_millis(50));
            }
            Err(error) => return Err(format!("Hub 身份握手失败：{error}")),
        }
    };
    stream
        .set_nonblocking(true)
        .map_err(|error| format!("无法保护身份握手读取：{error}"))?;
    let read_deadline = Instant::now() + Duration::from_secs(2);
    let mut raw = Vec::new();
    let mut chunk = [0_u8; 1024];
    loop {
        match stream.read(&mut chunk) {
            Ok(0) => break,
            Ok(size) => {
                raw.extend_from_slice(&chunk[..size]);
                if raw.len() > 8192 {
                    return Err("Hub 身份证明过大".to_string());
                }
                if raw.contains(&b'\n') {
                    break;
                }
            }
            Err(error)
                if error.kind() == std::io::ErrorKind::WouldBlock
                    || error.kind() == std::io::ErrorKind::Interrupted =>
            {
                if Instant::now() >= read_deadline {
                    return Err("Hub 身份证明读取超时".to_string());
                }
                thread::sleep(Duration::from_millis(20));
            }
            Err(error) => return Err(format!("无法读取 Hub 身份证明：{error}")),
        }
    }
    let proof: IdentityProof =
        serde_json::from_slice(&raw).map_err(|_| "Hub 身份证明格式无效".to_string())?;
    #[cfg(unix)]
    let pid_is_owned =
        proof.pid > 1 && unsafe { libc::getpgid(proof.pid as i32) } == expected_pid as i32;
    #[cfg(not(unix))]
    let pid_is_owned = proof.pid == expected_pid;
    if !pid_is_owned
        || proof.hub_version != expected_version
        || proof.listen_port != expected_port
        || proof.nonce != nonce
    {
        return Err("Hub 身份证明与本次启动不匹配".to_string());
    }
    let mut mac =
        Hmac::<Sha256>::new_from_slice(secret.as_bytes()).map_err(|_| "HMAC 初始化失败")?;
    mac.update(
        format!(
            "{}{}{}{}",
            nonce, proof.pid, expected_version, expected_port
        )
        .as_bytes(),
    );
    let supplied = hex_decode(&proof.proof).ok_or_else(|| "Hub HMAC 证明编码无效".to_string())?;
    mac.verify_slice(&supplied)
        .map_err(|_| "Hub HMAC 身份验证失败".to_string())
}

#[cfg(windows)]
fn verify_identity(
    listener: crate::windows::IdentityListener,
    expected_pid: u32,
    expected_version: &str,
    expected_port: u16,
    nonce: &str,
    secret: &str,
) -> Result<(), String> {
    let raw = listener.read(expected_pid)?;
    let proof: IdentityProof = serde_json::from_slice(&raw).map_err(|_| "Hub 身份证明格式无效")?;
    if proof.pid != expected_pid
        || proof.hub_version != expected_version
        || proof.listen_port != expected_port
        || proof.nonce != nonce
    {
        return Err("Hub 身份证明与本次启动不匹配".into());
    }
    let mut mac =
        Hmac::<Sha256>::new_from_slice(secret.as_bytes()).map_err(|_| "HMAC 初始化失败")?;
    mac.update(format!("{nonce}{}{expected_version}{expected_port}", proof.pid).as_bytes());
    let supplied = hex_decode(&proof.proof).ok_or("Hub HMAC 证明编码无效")?;
    mac.verify_slice(&supplied)
        .map_err(|_| "Hub HMAC 身份验证失败".into())
}

#[cfg(not(any(unix, windows)))]
fn verify_identity(
    _listener: (),
    _expected_pid: u32,
    _expected_version: &str,
    _expected_port: u16,
    _nonce: &str,
    _secret: &str,
) -> Result<(), String> {
    Err("当前平台尚未接入 Named Pipe 身份验证".to_string())
}

fn hex_decode(value: &str) -> Option<Vec<u8>> {
    if !value.is_ascii() || value.len() % 2 != 0 {
        return None;
    }
    (0..value.len())
        .step_by(2)
        .map(|index| u8::from_str_radix(&value[index..index + 2], 16).ok())
        .collect()
}

fn graceful_stop(child: &mut Child) {
    #[cfg(unix)]
    {
        let pid = child.id() as i32;
        unsafe {
            libc::kill(-pid, libc::SIGTERM);
        }
        let deadline = Instant::now() + Duration::from_secs(3);
        while Instant::now() < deadline {
            if child.try_wait().ok().flatten().is_some() {
                return;
            }
            thread::sleep(Duration::from_millis(100));
        }
        unsafe {
            libc::kill(-pid, libc::SIGKILL);
        }
        let _ = child.wait();
    }
    #[cfg(windows)]
    {
        if let Some(mut stdin) = child.stdin.take() {
            let _ = stdin.write_all(b"shutdown\n");
            let _ = stdin.flush();
        }
        let deadline = Instant::now() + Duration::from_secs(12);
        while Instant::now() < deadline {
            if child.try_wait().ok().flatten().is_some() {
                return;
            }
            thread::sleep(Duration::from_millis(100));
        }
        let _ = child.kill();
        let _ = child.wait();
    }
    #[cfg(not(any(unix, windows)))]
    {
        let _ = child.kill();
        let _ = child.wait();
    }
}

fn open_log(path: &Path) -> Result<File, String> {
    let file = OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
        .map_err(|error| format!("无法打开日志文件 {}：{error}", path.display()))?;
    #[cfg(unix)]
    fs::set_permissions(path, fs::Permissions::from_mode(0o600))
        .map_err(|error| format!("无法保护日志文件 {}：{error}", path.display()))?;
    Ok(file)
}

fn sha256_file(path: &Path) -> Result<String, String> {
    use sha2::Digest;
    let mut file =
        File::open(path).map_err(|error| format!("无法校验 {}：{error}", path.display()))?;
    let mut digest = Sha256::new();
    let mut buffer = [0_u8; 64 * 1024];
    loop {
        let read = file
            .read(&mut buffer)
            .map_err(|error| format!("无法校验 {}：{error}", path.display()))?;
        if read == 0 {
            break;
        }
        digest.update(&buffer[..read]);
    }
    Ok(format!("{:x}", digest.finalize()))
}

fn now_millis() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;
    #[cfg(unix)]
    use std::os::unix::net::UnixStream;

    #[test]
    fn invalid_proof_encoding_is_rejected_without_panicking() {
        for value in ["é", "🙂", "x0", "a"] {
            assert!(hex_decode(value).is_none());
        }
        assert_eq!(hex_decode("01ff"), Some(vec![1, 255]));
    }

    #[cfg(windows)]
    fn windows_proof(
        nonce: &str,
        secret: &str,
        bad_mac: bool,
        wrong_pid: bool,
    ) -> Result<(), String> {
        let (path, listener) = create_identity_listener(Path::new("unused"))?;
        let pid = std::process::id();
        let mut mac = Hmac::<Sha256>::new_from_slice(secret.as_bytes()).unwrap();
        mac.update(format!("{nonce}{pid}2.0.08765").as_bytes());
        let payload = serde_json::json!({ "pid": pid, "hub_version": "2.0.0", "listen_port": 8765, "nonce": nonce,
            "proof": if bad_mac { "00".repeat(32) } else { format!("{:x}", mac.finalize().into_bytes()) } });
        let writer = thread::spawn(move || {
            let mut file = OpenOptions::new()
                .read(true)
                .write(true)
                .open(path)
                .unwrap();
            serde_json::to_writer(&mut file, &payload).unwrap();
            file.write_all(b"\n").unwrap();
            if !wrong_pid {
                let mut receipt = [0u8; 9];
                file.read_exact(&mut receipt).unwrap();
                assert_eq!(&receipt, b"received\n");
                file.write_all(b"ack\n").unwrap();
            } else {
                thread::sleep(Duration::from_millis(200));
            }
        });
        let result = verify_identity(
            listener,
            if wrong_pid { pid + 1 } else { pid },
            "2.0.0",
            8765,
            "nonce",
            secret,
        );
        writer.join().unwrap();
        result
    }

    #[cfg(windows)]
    #[test]
    fn windows_pipe_checks_pid_nonce_and_mac() {
        assert!(windows_proof("nonce", "secret", false, false).is_ok());
        assert!(windows_proof("old-nonce", "secret", false, false).is_err());
        assert!(windows_proof("nonce", "secret", true, false).is_err());
        assert!(windows_proof("nonce", "secret", false, true).is_err());
    }

    fn test_supervisor(support_dir: PathBuf) -> HubSupervisor {
        let paths = RuntimePaths {
            runtime_dir: support_dir.join("runtime"),
            data_dir: support_dir.join("data"),
            log_dir: support_dir.join("logs"),
            backup_dir: support_dir.join("backups"),
            config_dir: support_dir.join("config"),
            updates_dir: support_dir.join("updates"),
            legacy_data_dir: None,
        };
        paths.ensure().unwrap();
        HubSupervisor {
            paths,
            child: None,
            #[cfg(windows)]
            job: None,
            data_lock: None,
            status: RuntimeStatus::new("checking", "test", false),
            restart_times: VecDeque::new(),
            expected_hub_version: "2.0.0".to_string(),
            agent_plane_enabled: false,
            mobile_relay_enabled: false,
            mobile_relay_url: "https://relay.example.com".to_string(),
        }
    }

    #[test]
    fn data_directory_lock_rejects_a_second_hub() {
        let directory = std::env::temp_dir().join(format!(
            "tliao-data-lock-test-{}-{}",
            std::process::id(),
            random_secret(6)
        ));
        let mut first = test_supervisor(directory.clone());
        let mut second = test_supervisor(directory.clone());
        first.acquire_data_lock().unwrap();
        assert!(second.acquire_data_lock().is_err());
        first.data_lock = None;
        second.acquire_data_lock().unwrap();
        let _ = fs::remove_dir_all(directory);
    }

    #[test]
    fn restart_limiter_allows_only_three_attempts_per_five_minutes() {
        let directory = std::env::temp_dir().join(format!(
            "tliao-restart-test-{}-{}",
            std::process::id(),
            random_secret(6)
        ));
        let mut supervisor = test_supervisor(directory.clone());
        assert!(supervisor.record_restart().is_ok());
        assert!(supervisor.record_restart().is_ok());
        assert!(supervisor.record_restart().is_ok());
        assert!(supervisor.record_restart().is_err());
        let _ = fs::remove_dir_all(directory);
    }

    #[test]
    fn occupied_tcp_port_is_detected_before_hub_spawn() {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        assert!(port_is_open(port));
        drop(listener);
    }

    #[cfg(feature = "qa")]
    #[test]
    fn qa_build_uses_isolated_port_and_keychain_namespace() {
        assert_eq!(HUB_PORT, 18765);
        assert_eq!(HUB_URL, "http://127.0.0.1:18765");
        assert!(KEYCHAIN_ADMIN_SERVICE.starts_with("local.agenthub.qa."));
        assert!(KEYCHAIN_DEVICE_SERVICE.starts_with("local.agenthub.qa."));
        assert!(KEYCHAIN_BACKUP_SERVICE.starts_with("local.agenthub.qa."));
    }

    #[test]
    #[cfg(unix)]
    fn unix_identity_proof_uses_bounded_nonblocking_read() {
        let directory = PathBuf::from("/tmp").join(format!(
            "tliao-identity-test-{}-{}",
            std::process::id(),
            random_secret(6)
        ));
        fs::create_dir_all(&directory).unwrap();
        let (socket_path, listener) = create_identity_listener(&directory).unwrap();
        let nonce = "test-nonce";
        let secret = "test-bootstrap-secret";
        let version = "2.0.0";
        let port = 8765;
        let pid = std::process::id();
        let process_group = unsafe { libc::getpgid(pid as i32) } as u32;
        let mut mac = Hmac::<Sha256>::new_from_slice(secret.as_bytes()).unwrap();
        mac.update(format!("{nonce}{pid}{version}{port}").as_bytes());
        let proof = serde_json::json!({
            "pid": pid,
            "hub_version": version,
            "listen_port": port,
            "nonce": nonce,
            "proof": format!("{:x}", mac.finalize().into_bytes()),
        });
        let writer = thread::spawn(move || {
            let mut stream = UnixStream::connect(socket_path).unwrap();
            serde_json::to_writer(&mut stream, &proof).unwrap();
            stream.write_all(b"\n").unwrap();
        });

        verify_identity(listener, process_group, version, port, nonce, secret).unwrap();
        writer.join().unwrap();
        let _ = fs::remove_dir_all(directory);
    }

    #[cfg(all(windows, feature = "qa"))]
    #[test]
    fn packaged_windows_sidecar_authenticates_restarts_and_stops() {
        let directory =
            std::env::temp_dir().join(format!("tliao-测试 lifecycle-{}", random_secret(8)));
        let mut supervisor = test_supervisor(directory.clone());
        supervisor.paths.runtime_dir =
            PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("resources/runtime");
        supervisor = HubSupervisor::new(
            supervisor.paths.clone(),
            env!("CARGO_PKG_VERSION").into(),
            false,
            false,
            "https://relay.example.com".into(),
        )
        .unwrap();
        let outcome = (|| -> Result<(), String> {
            let first = supervisor.start_or_attach()?;
            assert!(first.authenticated && first.owned_by_shell);
            let session = supervisor.begin_admin_session()?;
            assert!(!session.session_token.is_empty());
            let response = Client::new()
                .get(format!("{HUB_URL}/admin/v1/agents"))
                .send()
                .map_err(|e| e.to_string())?;
            assert!(
                !response.status().is_success(),
                "Unauthenticated admin access must fail"
            );
            let second = supervisor.restart()?;
            assert!(second.authenticated);
            assert_ne!(first.pid, second.pid);
            supervisor.stop_owned();
            assert!(!port_is_open(HUB_PORT));
            for name in [
                ".agent_hub_token",
                ".agent_hub_device_secret",
                ".agent_hub_backup_secret",
            ] {
                assert!(!directory.join("data").join(name).exists());
            }
            let log = fs::read_to_string(supervisor.paths.log_dir.join("hub-sidecar.log")).unwrap();
            assert!(
                log.contains("Application shutdown complete"),
                "Graceful shutdown missing: {log}"
            );
            Ok(())
        })();
        supervisor.stop_owned();
        let diagnostic = outcome.as_ref().err().map(|error| {
            let log_path = supervisor.paths.log_dir.join("hub-sidecar.log");
            let tail = fs::read_to_string(log_path)
                .unwrap_or_else(|err| format!("No sidecar log available: {err}"));
            let mut lines: Vec<&str> = tail.lines().rev().take(24).collect();
            lines.reverse();
            format!("{error}\nPackaged QA sidecar log:\n{}", lines.join("\n"))
        });
        let _ = fs::remove_dir_all(directory);
        if let Some(error) = diagnostic {
            panic!("{error}");
        }
    }
}
