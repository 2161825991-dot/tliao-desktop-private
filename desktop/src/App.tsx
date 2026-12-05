import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  archiveTask,
  actOnInvite,
  confirmMobileRelayPairing,
  createMobileRelayPairing,
  createPairingInvite,
  createInvite,
  createTask,
  deleteTask,
  listAgents,
  listEvents,
  listInvites,
  listMessages,
  listTasks,
  getMobileRelayStatus,
  pingAgent,
  repairAgent,
  removeAgent,
  renameAgent,
  refreshMobileRelayPairing,
  restoreTask,
  sendMessage,
  setAgentEnabled,
  revokeMobileRelayDevice,
  type Agent,
  type ChatMessage,
  type Task,
  type Invite,
  type MobileRelayStatus,
} from "./api";
import QRCode from "qrcode";
import { MutationGate } from "./mutationGate";
import {
  checkUpdate,
  getRuntimeConfig,
  getRuntimeStatus,
  exportDiagnostics,
  completeOnboarding,
  hideWindow,
  listenRuntimeStatus,
  notifyNewMessage,
  openLogsDirectory,
  quitApp,
  restartHub,
  setAgentPlaneEnabled,
  setLaunchAtLogin,
  startHub,
  type RuntimeConfig,
  type RuntimeStatus,
} from "./runtime";

type View = "chats" | "agents" | "archived" | "settings";
const MAX_TASK_PARTICIPANTS = 8;

const initialStatus: RuntimeStatus = {
  phase: "checking",
  hubUrl: "http://127.0.0.1:8765",
  version: null,
  pid: null,
  ownedByShell: false,
  authenticated: false,
  agentPlaneEnabled: false,
  detail: "正在连接本地 Hub…",
  checkedAt: Date.now(),
};

const phaseCopy: Record<RuntimeStatus["phase"], { label: string; tone: string }> = {
  checking: { label: "检查中", tone: "waiting" },
  starting: { label: "启动中", tone: "waiting" },
  authenticating: { label: "身份验证中", tone: "waiting" },
  running: { label: "运行正常", tone: "healthy" },
  degraded: { label: "连接波动", tone: "warning" },
  restarting: { label: "恢复中", tone: "waiting" },
  failed: { label: "启动失败", tone: "danger" },
  stopped: { label: "已停止", tone: "muted" },
};

const navItems: { view: View; icon: string; label: string }[] = [
  { view: "chats", icon: "◉", label: "会话" },
  { view: "agents", icon: "◇", label: "Agent" },
  { view: "archived", icon: "⌁", label: "归档" },
];

function formatTime(value?: string) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  const today = new Date();
  if (date.toDateString() === today.toDateString()) {
    return date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
  }
  return date.toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit" });
}

function participants(task?: Task) {
  if (!task?.participants) return [];
  try {
    const value = JSON.parse(task.participants);
    return Array.isArray(value) ? value.map(String) : [];
  } catch {
    return [];
  }
}

function errorText(cause: unknown) {
  return cause instanceof Error ? cause.message : String(cause);
}

export default function App() {
  const [status, setStatus] = useState(initialStatus);
  const [config, setConfig] = useState<RuntimeConfig | null>(null);
  const [view, setView] = useState<View>("chats");
  const [tasks, setTasks] = useState<Task[]>([]);
  const [archivedTasks, setArchivedTasks] = useState<Task[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [invites, setInvites] = useState<Invite[]>([]);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [selectedTaskId, setSelectedTaskId] = useState<number | null>(null);
  const [selectedAgentId, setSelectedAgentId] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [composer, setComposer] = useState("");
  const [busy, setBusy] = useState(false);
  const [loadingData, setLoadingData] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showCreate, setShowCreate] = useState(false);
  const [showInvite, setShowInvite] = useState(false);
  const [inviteResult, setInviteResult] = useState("");
  const [inviteWindowsCommand, setInviteWindowsCommand] = useState("");
  const [taskRemoval, setTaskRemoval] = useState<{
    id: number;
    title: string;
    archived: boolean;
  } | null>(null);
  const messageEnd = useRef<HTMLDivElement>(null);
  const selectedTaskIdRef = useRef<number | null>(null);
  const mutationGate = useRef(new MutationGate());
  const dataRequestVersion = useRef(0);
  const messageRequestVersion = useRef(0);
  const dataRefreshInFlight = useRef<Promise<void> | null>(null);
  const dataRefreshQueued = useRef(false);
  const eventPollError = useRef<string | null>(null);

  const selectedTask = useMemo(
    () => [...tasks, ...archivedTasks].find((task) => task.id === selectedTaskId),
    [archivedTasks, selectedTaskId, tasks],
  );
  const selectedAgent = agents.find((agent) => agent.id === selectedAgentId);
  const visibleTasks = (view === "archived" ? archivedTasks : tasks).filter((task) =>
    `${task.title} ${task.text || ""} ${participants(task).join(" ")}`
      .toLowerCase()
      .includes(search.toLowerCase()),
  );
  const phase = phaseCopy[status.phase];

  useEffect(() => {
    selectedTaskIdRef.current = selectedTaskId;
  }, [selectedTaskId]);

  const refreshRuntime = useCallback(async () => {
    try {
      const [nextStatus, nextConfig] = await Promise.all([
        getRuntimeStatus(),
        getRuntimeConfig(),
      ]);
      setStatus(nextStatus);
      setConfig(nextConfig);
    } catch (cause) {
      setError(errorText(cause));
    }
  }, []);

  const refreshData = useCallback(async () => {
    if (status.phase !== "running" || !status.authenticated) return;
    if (dataRefreshInFlight.current) {
      dataRefreshQueued.current = true;
      await dataRefreshInFlight.current;
      return;
    }

    const run = (async () => {
      do {
        dataRefreshQueued.current = false;
        const requestVersion = ++dataRequestVersion.current;
        setLoadingData(true);
        try {
          const [active, archived, nextAgents, nextInvites] = await Promise.all([
            listTasks(),
            listTasks(true),
            listAgents(),
            listInvites(),
          ]);
          if (requestVersion !== dataRequestVersion.current) continue;
          setTasks(active);
          setArchivedTasks(archived);
          setAgents(nextAgents);
          setInvites(nextInvites);
          setSelectedTaskId((current) => {
            const allTasks = [...active, ...archived];
            return allTasks.some((item) => item.id === current)
              ? current
              : active[0]?.id ?? archived[0]?.id ?? null;
          });
          setSelectedAgentId((current) =>
            nextAgents.some((item) => item.id === current)
              ? current
              : nextAgents[0]?.id ?? null,
          );
          setError(null);
        } catch (cause) {
          if (requestVersion === dataRequestVersion.current) {
            setError(errorText(cause));
          }
        } finally {
          if (requestVersion === dataRequestVersion.current) {
            setLoadingData(false);
          }
        }
      } while (dataRefreshQueued.current);
    })();

    dataRefreshInFlight.current = run;
    try {
      await run;
    } finally {
      if (dataRefreshInFlight.current === run) {
        dataRefreshInFlight.current = null;
      }
    }
  }, [status.authenticated, status.phase]);

  const refreshMessages = useCallback(async (taskId: number) => {
    const requestVersion = ++messageRequestVersion.current;
    try {
      const data = await listMessages(taskId);
      if (
        selectedTaskIdRef.current !== taskId ||
        requestVersion !== messageRequestVersion.current
      ) return;
      setMessages(data.messages);
      setHasMore(Boolean(data.has_more));
      requestAnimationFrame(() =>
        messageEnd.current?.scrollIntoView({ block: "end" }),
      );
    } catch (cause) {
      if (
        selectedTaskIdRef.current === taskId &&
        requestVersion === messageRequestVersion.current
      ) {
        setError(errorText(cause));
      }
    }
  }, []);

  useEffect(() => {
    void refreshRuntime();
    let unsubscribe: (() => void) | undefined;
    void listenRuntimeStatus((next) => {
      setStatus(next);
      if (next.phase === "running") void getRuntimeConfig().then(setConfig);
    }).then((fn) => {
      unsubscribe = fn;
    });
    return () => unsubscribe?.();
  }, [refreshRuntime]);

  useEffect(() => {
    void refreshData();
  }, [refreshData]);

  useEffect(() => {
    if ((view === "chats" || view === "archived") && selectedTaskId) {
      setMessages([]);
      void refreshMessages(selectedTaskId);
    }
  }, [refreshMessages, selectedTaskId, view]);

  useEffect(() => {
    if (status.phase !== "running" || !status.authenticated) return;
    let cancelled = false;
    let polling = false;
    let cursor = Number(localStorage.getItem("tliao.last_applied_seq") || 0);
    const poll = async () => {
      if (polling) return;
      polling = true;
      try {
        const { events } = await listEvents(cursor);
        if (eventPollError.current) {
          const recoveredError = eventPollError.current;
          eventPollError.current = null;
          setError((current) => (current === recoveredError ? null : current));
        }
        if (cancelled || events.length === 0) return;
        const unseen = events.filter((event) => event.seq > cursor);
        if (unseen.length === 0) return;
        cursor = Math.max(...unseen.map((event) => event.seq));
        localStorage.setItem("tliao.last_applied_seq", String(cursor));
        const currentTask = selectedTaskIdRef.current;
        if (
          currentTask &&
          unseen.some(
            (event) =>
              event.task_id === currentTask &&
              event.event_type.startsWith("message."),
          )
        ) {
          await refreshMessages(currentTask);
        }
        const latestMessage = [...unseen]
          .reverse()
          .find(
            (event) =>
              event.event_type === "message.created" &&
              event.payload.from !== "user",
          );
        if (latestMessage && document.hidden) {
          const sender = String(latestMessage.payload.from || "Agent");
          const content = String(latestMessage.payload.content || "发来一条新消息");
          await notifyNewMessage(sender, content).catch(() => undefined);
        }
        if (
          unseen.some(
            (event) =>
              event.event_type.startsWith("task.") ||
              event.event_type.startsWith("agent.") ||
              event.event_type.startsWith("invite."),
          )
        ) {
          await refreshData();
        }
      } catch (cause) {
        if (!cancelled) {
          const message = errorText(cause);
          eventPollError.current = message;
          setError(message);
        }
      } finally {
        polling = false;
      }
    };
    void poll();
    const timer = window.setInterval(() => void poll(), 2000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [refreshData, refreshMessages, status.authenticated, status.phase]);

  const runRuntimeAction = async (
    operation: string,
    action: () => Promise<RuntimeStatus>,
  ) =>
    mutationGate.current.run(operation, async () => {
      setBusy(true);
      setError(null);
      try {
        setStatus(await action());
      } catch (cause) {
        setError(errorText(cause));
      } finally {
        setBusy(false);
      }
    });

  const submitMessage = async () => {
    const content = composer.trim();
    if (!selectedTask || !content) return;
    const taskId = selectedTask.id;
    const operation = `message.send:${taskId}:${content}`;
    await mutationGate.current.run(operation, async (idempotencyKey) => {
      setBusy(true);
      try {
        await sendMessage(taskId, content, idempotencyKey);
        setComposer((current) => current.trim() === content ? "" : current);
        await refreshMessages(taskId);
      } catch (cause) {
        setError(errorText(cause));
      } finally {
        setBusy(false);
      }
    });
  };

  const loadOlder = async () => {
    if (!selectedTask || messages.length === 0) return;
    const taskId = selectedTask.id;
    const before = messages[0].message_id;
    await mutationGate.current.run(
      `messages.older:${taskId}:${before}`,
      async () => {
        setBusy(true);
        try {
          const data = await listMessages(taskId, before);
          if (selectedTaskIdRef.current !== taskId) return;
          setMessages((current) => {
            const known = new Set(current.map((item) => item.message_id));
            return [
              ...data.messages.filter((item) => !known.has(item.message_id)),
              ...current,
            ];
          });
          setHasMore(Boolean(data.has_more));
        } catch (cause) {
          setError(errorText(cause));
        } finally {
          setBusy(false);
        }
      },
    );
  };

  const changeView = (next: View) => {
    setView(next);
    setSearch("");
    if (next === "chats") setSelectedTaskId(tasks[0]?.id ?? null);
    if (next === "archived") setSelectedTaskId(archivedTasks[0]?.id ?? null);
  };

  const performTaskRemoval = async (target: NonNullable<typeof taskRemoval>) => {
    const { archived, id: taskId } = target;
    await mutationGate.current.run(
      `task.${archived ? "delete" : "archive"}:${taskId}`,
      async (idempotencyKey) => {
        setBusy(true);
        try {
          if (archived) await deleteTask(taskId, idempotencyKey);
          else await archiveTask(taskId, idempotencyKey);
          await refreshData();
        } catch (cause) {
          setError(errorText(cause));
          throw cause;
        } finally {
          setBusy(false);
        }
      },
    );
  };

  const performTaskRestore = async () => {
    if (!selectedTask) return;
    const taskId = selectedTask.id;
    await mutationGate.current.run(
      `task.restore:${taskId}`,
      async (idempotencyKey) => {
        setBusy(true);
        try {
          await restoreTask(taskId, idempotencyKey);
          await refreshData();
        } catch (cause) {
          setError(errorText(cause));
        } finally {
          setBusy(false);
        }
      },
    );
  };

  const runtimeFacts = [
    ["Hub", status.version ? `v${status.version}` : "等待识别"],
    ["地址", status.hubUrl.replace("http://", "")],
    ["进程", status.pid ? `PID ${status.pid}` : "尚未托管"],
    ["身份", status.authenticated ? "已验证" : "未验证"],
  ];

  return (
    <main className="desktop-shell">
      <aside className="nav-rail">
        <div className="brand-mark" aria-label="t聊">t</div>
        <nav aria-label="主要导航">
          {navItems.map((item) => (
            <button
              className={`rail-button ${view === item.view ? "active" : ""}`}
              key={item.view}
              onClick={() => changeView(item.view)}
              title={item.label}
              type="button"
            >
              <span>{item.icon}</span>
              <small>{item.label}</small>
            </button>
          ))}
        </nav>
        <button
          className={`rail-button settings ${view === "settings" ? "active" : ""}`}
          onClick={() => changeView("settings")}
          title="设置"
          type="button"
        >
          <span>⚙</span>
          <small>设置</small>
        </button>
      </aside>

      <section className="conversation-panel">
        <div className="panel-heading">
          <div>
            <p className="eyebrow">T LIAO</p>
            <h1>
              {view === "agents"
                ? "Agent"
                : view === "archived"
                  ? "已归档"
                  : view === "settings"
                    ? "设置"
                    : "消息"}
            </h1>
          </div>
          {view === "chats" && (
            <button className="round-button" onClick={() => setShowCreate(true)} type="button" aria-label="新建会话">＋</button>
          )}
          {view === "agents" && (
            <button className="round-button" onClick={() => setShowInvite(true)} type="button" aria-label="添加 Agent">＋</button>
          )}
        </div>
        {(view === "chats" || view === "archived" || view === "agents") && (
          <label className="search-box">
            <span>⌕</span>
            <input
              aria-label="搜索"
              onChange={(event) => setSearch(event.target.value)}
              placeholder="搜索"
              value={search}
            />
          </label>
        )}

        <div className="conversation-list scrollable">
          {(view === "chats" || view === "archived") &&
            visibleTasks.map((task, index) => (
              <button
                className={`conversation ${task.id === selectedTaskId ? "selected" : ""}`}
                type="button"
                key={task.id}
                onClick={() => setSelectedTaskId(task.id)}
              >
                <span className={`avatar avatar-${index % 3}`}>{task.title.slice(0, 1)}</span>
                <span className="conversation-copy">
                  <span className="conversation-title">
                    <strong>{task.title}</strong>
                    <time>{formatTime(task.updated_at)}</time>
                  </span>
                  <span>{participants(task).length} 位成员 · {task.status}</span>
                </span>
              </button>
            ))}
          {view === "agents" &&
            agents
              .filter((agent) =>
                `${agent.name || ""} ${agent.id}`.toLowerCase().includes(search.toLowerCase()),
              )
              .map((agent, index) => (
                <button
                  className={`conversation ${agent.id === selectedAgentId ? "selected" : ""}`}
                  type="button"
                  key={agent.id}
                  onClick={() => setSelectedAgentId(agent.id)}
                >
                  <span className={`avatar avatar-${index % 3}`}>{(agent.name || agent.id).slice(0, 1)}</span>
                  <span className="conversation-copy">
                    <span className="conversation-title"><strong>{agent.name || agent.id}</strong></span>
                    <span>{agent.approval_status === "pending" ? "等待批准" : agent.enabled ? agent.status : "已暂停"}</span>
                  </span>
                  <i className={`online-dot ${agent.status !== "online" ? "offline" : ""}`} />
                </button>
              ))}
          {view === "settings" && (
            <div className="settings-index">
              <button className="settings-index-item active" type="button">通用设置</button>
              <button className="settings-index-item" onClick={() => void openLogsDirectory()} type="button">日志与诊断</button>
            </div>
          )}
          {!loadingData &&
            ((view === "agents" && agents.length === 0) ||
              ((view === "chats" || view === "archived") && visibleTasks.length === 0)) && (
              <p className="empty-list">暂无内容</p>
            )}
        </div>
        <div className="background-hint">
          <span className="pulse-dot" />
          关闭窗口后仍在后台运行
        </div>
      </section>

      <section className="content-panel">
        <header className="content-header">
          <div>
            <h2>
              {view === "agents"
                ? selectedAgent?.name || selectedAgent?.id || "Agent 管理"
                : view === "settings"
                  ? "通用设置"
                  : selectedTask?.title || "t聊"}
            </h2>
            <p>
              {view === "agents"
                ? selectedAgent?.id || "管理连接、名称和设备状态"
                : view === "settings"
                  ? "桌面后台与本地服务"
                  : selectedTask
                    ? `${participants(selectedTask).length} 位成员`
                    : "本地多智能体协作"}
            </p>
          </div>
          <div className={`status-pill ${phase.tone}`}><span />{phase.label}</div>
        </header>

        {status.phase !== "running" || !status.authenticated ? (
          <RuntimeState
            busy={busy}
            error={error}
            facts={runtimeFacts}
            phase={phase}
            status={status}
            onLogs={() => void openLogsDirectory()}
            onRestart={() => void runRuntimeAction("runtime.restart", restartHub)}
            onStart={() => void runRuntimeAction("runtime.start", startHub)}
          />
        ) : view === "agents" ? (
          <AgentDetail
            agent={selectedAgent}
            invite={invites.find(
              (invite) =>
                invite.claimed_by === selectedAgent?.id &&
                ["claimed", "pending"].includes(invite.status),
            )}
            busy={busy}
            onAction={async (operation, action) =>
              mutationGate.current.run(operation, async (idempotencyKey) => {
                setBusy(true);
                setError(null);
                try {
                  await action(idempotencyKey);
                  const next = await listAgents();
                  setAgents(next);
                  return true;
                } catch (cause) {
                  setError(errorText(cause));
                  return false;
                } finally {
                  setBusy(false);
                }
              })
            }
          />
        ) : view === "settings" ? (
          <SettingsView
            config={config}
            status={status}
            onConfig={setConfig}
            onStatus={setStatus}
            onError={setError}
          />
        ) : selectedTask ? (
          <div className="chat-layout">
            <div className="chat-toolbar">
              <span>{selectedTask.archived_at ? "已归档，只读" : "真实 Hub 会话"}</span>
              <div>
                {selectedTask.archived_at && (
                  <button
                    disabled={busy}
                    onClick={() => void performTaskRestore()}
                    type="button"
                  >恢复</button>
                )}
                <button
                  disabled={busy}
                  onClick={() =>
                    setTaskRemoval({
                      id: selectedTask.id,
                      title: selectedTask.title,
                      archived: Boolean(selectedTask.archived_at),
                    })
                  }
                  type="button"
                >
                  {selectedTask.archived_at ? "永久删除" : "归档"}
                </button>
              </div>
            </div>
            <div className="message-list">
              {hasMore && (
                <button className="load-more" disabled={busy} onClick={() => void loadOlder()} type="button">加载更早消息</button>
              )}
              {messages.map((message) => {
                const own = message.sender === "user";
                return (
                  <div className={`message-row ${own ? "own" : ""}`} key={message.message_id}>
                    {!own && <span className="message-avatar">{message.sender.slice(0, 1)}</span>}
                    <div className="message-block">
                      <span className="message-sender">{own ? "我" : message.sender} · {formatTime(message.created_at)}</span>
                      <div className="message-bubble">{message.content}</div>
                    </div>
                  </div>
                );
              })}
              {messages.length === 0 && <div className="empty-canvas">还没有消息，可以从这里开始。</div>}
              <div ref={messageEnd} />
            </div>
            <div className="composer">
              <textarea
                disabled={Boolean(selectedTask.archived_at)}
                onChange={(event) => setComposer(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.shiftKey) {
                    event.preventDefault();
                    void submitMessage();
                  }
                }}
                placeholder={selectedTask.archived_at ? "恢复会话后才能发送" : "输入消息，Enter 发送，Shift+Enter 换行"}
                value={composer}
              />
              <button
                className="primary-button"
                disabled={busy || !composer.trim() || Boolean(selectedTask.archived_at)}
                onClick={() => void submitMessage()}
                type="button"
              >发送</button>
            </div>
          </div>
        ) : (
          <div className="empty-canvas">暂无会话，点击左上角“＋”创建。</div>
        )}

        {error && status.phase === "running" && <div className="toast-error">{error}</div>}
        <footer className="content-footer">
          <span>关闭按钮只会隐藏窗口</span>
          <div>
            <button type="button" onClick={() => void hideWindow()}>隐藏到后台</button>
            <button type="button" onClick={() => void quitApp()}>彻底退出</button>
          </div>
        </footer>
      </section>

      {taskRemoval && (
        <ConfirmModal
          confirmLabel={taskRemoval.archived ? "永久删除" : "移入归档"}
          danger={taskRemoval.archived}
          message={
            taskRemoval.archived
              ? `确定永久删除“${taskRemoval.title}”吗？此操作不可撤销。`
              : `将“${taskRemoval.title}”移入归档？消息会保留。`
          }
          onCancel={() => setTaskRemoval(null)}
          onConfirm={async () => {
            await performTaskRemoval(taskRemoval);
            setTaskRemoval(null);
          }}
          title={taskRemoval.archived ? "永久删除会话" : "归档会话"}
        />
      )}
      {showCreate && (
        <CreateTaskModal
          agents={agents}
          onClose={() => setShowCreate(false)}
          onCreate={async (title, selected) => {
            await mutationGate.current.run(
              `task.create:${title}:${selected.join(",")}`,
              async (idempotencyKey) => {
                await createTask(title, selected, idempotencyKey);
                setShowCreate(false);
                await refreshData();
              },
            );
          }}
        />
      )}
      {showInvite && (
        <InviteModal
          defaultScope={config?.platform === "windows" ? "local" : "auto"}
          result={inviteResult}
          windowsCommand={inviteWindowsCommand}
          onClose={() => {
            setShowInvite(false);
            setInviteResult("");
            setInviteWindowsCommand("");
          }}
          onCreate={async (kind, name, scope) => {
            const operation = `invite.create:${kind}:${name}:${scope}`;
            await mutationGate.current.run(operation, async (idempotencyKey) => {
              if (scope === "auto" && !status.agentPlaneEnabled) {
                setStatus(await setAgentPlaneEnabled(true));
                setConfig(await getRuntimeConfig());
              }
              const { invite } = await createInvite(kind, name, idempotencyKey, scope);
              const text =
                invite.ai_instructions ||
                invite.install_command ||
                invite.invite_url ||
                invite.url ||
                JSON.stringify(invite, null, 2);
              setInviteResult(text);
              setInviteWindowsCommand(invite.bootstrap?.commands?.windows_powershell ?? "");
              try {
                await navigator.clipboard.writeText(text);
              } catch {
                throw new Error("邀请已生成，请使用“复制邀请”或“复制 Windows 命令”。");
              }
            });
          }}
        />
      )}
      {config && !config.onboardingCompleted && (
        <OnboardingModal
          initialLaunchAtLogin={config.launchAtLogin}
          onComplete={async (launchAtLogin, remoteAgents) => {
            if (launchAtLogin !== config.launchAtLogin) {
              await setLaunchAtLogin(launchAtLogin);
            }
            if (remoteAgents !== status.agentPlaneEnabled) {
              setStatus(await setAgentPlaneEnabled(remoteAgents));
            }
            setConfig(await completeOnboarding());
          }}
        />
      )}
    </main>
  );
}

function RuntimeState({
  busy,
  error,
  facts,
  phase,
  status,
  onLogs,
  onRestart,
  onStart,
}: {
  busy: boolean;
  error: string | null;
  facts: string[][];
  phase: { label: string; tone: string };
  status: RuntimeStatus;
  onLogs: () => void;
  onRestart: () => void;
  onStart: () => void;
}) {
  return (
    <div className="welcome-canvas">
      <div className="hero-icon"><span>t</span></div>
      <p className="hero-kicker">TLIAO DESKTOP</p>
      <h3>{status.phase === "failed" ? "本地服务需要处理" : "正在准备 t聊"}</h3>
      <p className="hero-description">{status.detail}</p>
      <article className="runtime-card">
        <div className="runtime-card-header">
          <div><span className="card-label">本地服务</span><h4>{phase.label}</h4></div>
          <div className={`orb ${phase.tone}`} />
        </div>
        <div className="facts-grid">
          {facts.map(([label, value]) => (
            <div key={label}><span>{label}</span><strong>{value}</strong></div>
          ))}
        </div>
        {error && <p className="error-message">{error}</p>}
        <div className="action-row">
          {status.phase === "failed" || status.phase === "stopped" ? (
            <button className="primary-button" disabled={busy} onClick={onStart} type="button">重新启动</button>
          ) : (
            <button className="secondary-button" disabled={busy} onClick={onRestart} type="button">重启 Hub</button>
          )}
          <button className="secondary-button" onClick={onLogs} type="button">打开日志</button>
        </div>
      </article>
    </div>
  );
}

function AgentDetail({
  agent,
  busy,
  invite,
  onAction,
}: {
  agent?: Agent;
  busy: boolean;
  invite?: Invite;
  onAction: (
    operation: string,
    action: (idempotencyKey: string) => Promise<unknown>,
  ) => Promise<boolean>;
}) {
  const [renaming, setRenaming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  if (!agent) return <div className="empty-canvas">暂无 Agent，点击左上角“＋”添加。</div>;
  return (
    <div className="detail-canvas">
      <div className="agent-identity">
        <span className="large-avatar">{(agent.name || agent.id).slice(0, 1)}</span>
        <div><h3>{agent.name || agent.id}</h3><p>{agent.id}</p></div>
        <span className={`agent-state ${agent.status}`}>{agent.enabled ? agent.status : "已暂停"}</span>
      </div>
      <div className="detail-grid">
        <div><span>批准状态</span><strong>{agent.approval_status || "已批准"}</strong></div>
        <div><span>最近心跳</span><strong>{formatTime(agent.last_seen_at) || "暂无"}</strong></div>
        <div><span>Connector</span><strong>{agent.connector_version || "未上报"}</strong></div>
        <div><span>运行状态</span><strong>{agent.enabled ? "允许接收" : "暂停接收"}</strong></div>
      </div>
      <div className="agent-actions">
        {agent.approval_status === "pending" && invite && (
          <>
            <button
              disabled={busy}
              onClick={() =>
                void onAction(
                  `invite.approve:${invite.id}`,
                  (idempotencyKey) =>
                    actOnInvite(invite.id, "approve", idempotencyKey),
                )
              }
              type="button"
            >允许接入</button>
            <button
              className="danger-button"
              disabled={busy}
              onClick={() =>
                void onAction(
                  `invite.reject:${invite.id}`,
                  (idempotencyKey) =>
                    actOnInvite(invite.id, "reject", idempotencyKey),
                )
              }
              type="button"
            >拒绝接入</button>
          </>
        )}
        <button disabled={busy} onClick={() => setRenaming(true)} type="button">修改名称</button>
        <button disabled={busy} onClick={() => void onAction(
          `agent.ping:${agent.id}`,
          (idempotencyKey) => pingAgent(agent.id, idempotencyKey),
        )} type="button">连接探测</button>
        <button disabled={busy} onClick={() => void onAction(
          `agent.repair:${agent.id}`,
          (idempotencyKey) => repairAgent(agent.id, idempotencyKey),
        )} type="button">自动修复</button>
        <button
          disabled={busy}
          onClick={() =>
            void onAction(`agent.repair-invite:${agent.id}`, async (idempotencyKey) => {
              const { invite } = await createPairingInvite(agent.id, idempotencyKey);
              const text =
                invite.ai_instructions ||
                invite.install_command ||
                invite.invite_url ||
                JSON.stringify(invite, null, 2);
              await navigator.clipboard.writeText(text);
              window.alert("重新配对邀请已复制；Agent ID、群聊和历史消息不会改变。");
            })
          }
          type="button"
        >重新配对</button>
        <button disabled={busy} onClick={() =>
          void onAction(
            `agent.${agent.enabled ? "pause" : "resume"}:${agent.id}`,
            (idempotencyKey) =>
              setAgentEnabled(agent.id, !Boolean(agent.enabled), idempotencyKey),
          )
        } type="button">
          {agent.enabled ? "暂停接收" : "恢复接收"}
        </button>
        <button className="danger-button" disabled={busy} onClick={() => setDeleting(true)} type="button">删除 Agent</button>
      </div>
      {renaming && (
        <RenameAgentModal
          agent={agent}
          onCancel={() => setRenaming(false)}
          onRename={async (name) => {
            const succeeded = await onAction(
              `agent.rename:${agent.id}:${name}`,
              (idempotencyKey) => renameAgent(agent.id, name, idempotencyKey),
            );
            if (succeeded) setRenaming(false);
          }}
        />
      )}
      {deleting && (
        <ConfirmModal
          confirmLabel="删除 Agent"
          danger
          message={`删除“${agent.name || agent.id}”后，设备凭据和待投递消息会一并撤销。此操作不可撤销。`}
          onCancel={() => setDeleting(false)}
          onConfirm={async () => {
            const succeeded = await onAction(
              `agent.delete:${agent.id}`,
              (idempotencyKey) => removeAgent(agent.id, idempotencyKey),
            );
            if (succeeded) setDeleting(false);
          }}
          title="确定删除这个 Agent？"
        />
      )}
    </div>
  );
}

function SettingsView({
  config,
  status,
  onConfig,
  onStatus,
  onError,
}: {
  config: RuntimeConfig | null;
  status: RuntimeStatus;
  onConfig: (value: RuntimeConfig) => void;
  onStatus: (value: RuntimeStatus) => void;
  onError: (value: string | null) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [relay, setRelay] = useState<MobileRelayStatus | null>(null);
  const [pairingQr, setPairingQr] = useState<string | null>(null);
  const actionGate = useRef(new MutationGate());
  const refreshRelay = useCallback(async () => {
    const next = await getMobileRelayStatus();
    setRelay(next);
    return next;
  }, []);

  useEffect(() => {
    if (status.phase !== "running" || !status.authenticated) return;
    void refreshRelay().catch((cause) => onError(errorText(cause)));
  }, [onError, refreshRelay, status.authenticated, status.phase]);

  useEffect(() => {
    let cancelled = false;
    const qr = relay?.pairing?.qr;
    if (!qr) {
      setPairingQr(null);
      return;
    }
    void QRCode.toDataURL(JSON.stringify(qr), {
      errorCorrectionLevel: "M",
      margin: 1,
      width: 220,
    })
      .then((value) => {
        if (!cancelled) setPairingQr(value);
      })
      .catch((cause) => onError(errorText(cause)));
    return () => {
      cancelled = true;
    };
  }, [onError, relay?.pairing?.qr]);

  useEffect(() => {
    const pairing = relay?.pairing;
    if (!pairing || pairing.status === "confirmed") return;
    const expiresAt = Date.parse(pairing.expires_at);
    if (Number.isFinite(expiresAt) && expiresAt <= Date.now()) {
      void refreshRelay().catch(() => undefined);
      return;
    }
    const timer = window.setInterval(() => {
      if (Number.isFinite(expiresAt) && expiresAt <= Date.now()) {
        window.clearInterval(timer);
        void refreshRelay().catch(() => undefined);
        return;
      }
      void refreshMobileRelayPairing(pairing.pairing_id)
        .then(refreshRelay)
        .catch(() => refreshRelay().catch(() => undefined));
    }, 2_000);
    return () => window.clearInterval(timer);
  }, [refreshRelay, relay?.pairing]);
  const update = async (action: () => Promise<void>) => {
    await actionGate.current.run("settings.update", async () => {
      setBusy(true);
      try {
        await action();
        onError(null);
      } catch (cause) {
        onError(errorText(cause));
      } finally {
        setBusy(false);
      }
    });
  };
  return (
    <div className="detail-canvas settings-view">
      <h3>后台与启动</h3>
      <SettingRow
        description="登录 Mac 后自动启动，并保持在菜单栏。"
        label="登录时启动 t聊"
        value={Boolean(config?.launchAtLogin)}
        disabled={busy}
        onChange={(enabled) =>
          void update(async () => onConfig(await setLaunchAtLogin(enabled)))
        }
      />
      <SettingRow
        description="仅绑定当前 RFC1918 或 Tailscale 私网地址，管理接口仍只在本机。"
        label="允许其他电脑的 Agent 连接"
        value={status.agentPlaneEnabled}
        disabled={busy}
        onChange={(enabled) =>
          void update(async () => onStatus(await setAgentPlaneEnabled(enabled)))
        }
      />
      <div className="settings-section">
        <h3>连接手机</h3>
        {!relay?.enabled ? (
          <p>当前版本尚未启用本地 Relay。启用后可在这里生成 5 分钟有效的手机配对码。</p>
        ) : (
          <>
            <p>
              Relay：{relay.supervisor.state} · {relay.relay_url || "本地服务"}
            </p>
            {!relay.pairing ? (
              <button
                className="secondary-button"
                disabled={busy}
                onClick={() =>
                  void update(async () => {
                    await createMobileRelayPairing("t聊桌面");
                    await refreshRelay();
                  })
                }
                type="button"
              >连接新手机</button>
            ) : (
              <div className="mobile-pairing-card">
                {pairingQr && (
                  <img alt="t聊手机配对二维码" height="220" src={pairingQr} width="220" />
                )}
                <div>
                  <strong>
                    {relay.pairing.status === "claimed" ? "请核对两端确认码" : "请用手机扫码"}
                  </strong>
                  {relay.pairing.comparison_code && (
                    <div className="comparison-code">{relay.pairing.comparison_code}</div>
                  )}
                  <p>二维码将在 {formatTime(relay.pairing.expires_at)} 失效。</p>
                  <div className="action-row">
                    <button
                      className="secondary-button"
                      disabled={busy}
                      onClick={() => void update(async () => { await refreshMobileRelayPairing(relay.pairing!.pairing_id); await refreshRelay(); })}
                      type="button"
                    >刷新状态</button>
                    {relay.pairing.status === "claimed" && relay.pairing.comparison_code && (
                      <button
                        className="primary-button"
                        disabled={busy}
                        onClick={() =>
                          void update(async () => {
                            await confirmMobileRelayPairing(
                              relay.pairing!.pairing_id,
                              relay.pairing!.comparison_code!,
                            );
                            await refreshRelay();
                          })
                        }
                        type="button"
                      >确认绑定</button>
                    )}
                  </div>
                </div>
              </div>
            )}
            {relay.devices.filter((device) => device.status === "active").map((device) => (
              <div className="mobile-device-row" key={device.device_id}>
                <span><strong>{device.display_name || "手机"}</strong><small>{device.device_id}</small></span>
                <button
                  className="danger-button"
                  disabled={busy}
                  onClick={() => {
                    if (!window.confirm(`确定撤销 ${device.display_name || "这台手机"}？`)) return;
                    void update(async () => { await revokeMobileRelayDevice(device.device_id); await refreshRelay(); });
                  }}
                  type="button"
                >撤销</button>
              </div>
            ))}
          </>
        )}
      </div>
      <div className="settings-section">
        <h3>数据与日志</h3>
        <p>数据库：{config?.dataDirectory || "正在读取"}</p>
        <p>日志：{config?.logDirectory || "正在读取"}</p>
        <div className="action-row">
          <button
            className="secondary-button"
            disabled={busy}
            onClick={() => void update(openLogsDirectory)}
            type="button"
          >打开日志目录</button>
          <button
            className="secondary-button"
            disabled={busy}
            onClick={() =>
              void update(async () => {
                const path = await exportDiagnostics();
                window.alert(`诊断文件已导出：\n${path}`);
              })
            }
            type="button"
          >导出脱敏诊断</button>
        </div>
      </div>
      <div className="settings-section">
        <h3>版本</h3>
        <p>桌面壳 {config?.shellVersion || "—"} · Hub {status.version || "—"}</p>
        <p>管理面固定为 {config?.managementHost || "127.0.0.1"}，永久凭据不会进入页面。</p>
        <button
          className="secondary-button"
          disabled={busy}
          onClick={() =>
            void update(async () => {
              const result = await checkUpdate();
              window.alert(result.message);
            })
          }
          type="button"
        >检查更新</button>
      </div>
    </div>
  );
}

function SettingRow({
  description,
  disabled,
  label,
  onChange,
  value,
}: {
  description: string;
  disabled: boolean;
  label: string;
  onChange: (value: boolean) => void;
  value: boolean;
}) {
  return (
    <label className="setting-row">
      <span><strong>{label}</strong><small>{description}</small></span>
      <input
        checked={value}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
        type="checkbox"
      />
    </label>
  );
}

function ConfirmModal({
  confirmLabel,
  danger = false,
  message,
  onCancel,
  onConfirm,
  title,
}: {
  confirmLabel: string;
  danger?: boolean;
  message: string;
  onCancel: () => void;
  onConfirm: () => Promise<void>;
  title: string;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submitting = useRef(false);
  useEffect(() => {
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !submitting.current) onCancel();
    };
    window.addEventListener("keydown", handleKey);
    return () => window.removeEventListener("keydown", handleKey);
  }, [onCancel]);
  return (
    <div
      className="modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !submitting.current) onCancel();
      }}
    >
      <form
        aria-modal="true"
        className="modal-card confirm-card"
        onSubmit={(event) => {
          event.preventDefault();
          if (submitting.current) return;
          submitting.current = true;
          setBusy(true);
          setError("");
          void onConfirm()
            .catch((cause) => setError(errorText(cause)))
            .finally(() => {
              submitting.current = false;
              setBusy(false);
            });
        }}
        role="dialog"
      >
        <div className="modal-header">
          <div><p className="eyebrow">CONFIRM ACTION</p><h3>{title}</h3></div>
          <button disabled={busy} onClick={onCancel} type="button">×</button>
        </div>
        <p className="confirm-copy">{message}</p>
        {error && <p className="error-message">{error}</p>}
        <div className="modal-actions">
          <button autoFocus className="secondary-button" disabled={busy} onClick={onCancel} type="button">取消</button>
          <button
            className={danger ? "danger-button" : "primary-button"}
            disabled={busy}
            type="submit"
          >
            {busy ? "处理中…" : confirmLabel}
          </button>
        </div>
      </form>
    </div>
  );
}

function RenameAgentModal({
  agent,
  onCancel,
  onRename,
}: {
  agent: Agent;
  onCancel: () => void;
  onRename: (name: string) => Promise<void>;
}) {
  const [name, setName] = useState(agent.name || agent.id);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submitting = useRef(false);
  useEffect(() => {
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !submitting.current) onCancel();
    };
    window.addEventListener("keydown", handleKey);
    return () => window.removeEventListener("keydown", handleKey);
  }, [onCancel]);
  return (
    <div
      className="modal-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !submitting.current) onCancel();
      }}
    >
      <form
        aria-modal="true"
        className="modal-card confirm-card"
        onSubmit={(event) => {
          event.preventDefault();
          const normalized = name.trim();
          if (!normalized) {
            setError("名称不能为空。");
            return;
          }
          if (submitting.current) return;
          submitting.current = true;
          setBusy(true);
          setError("");
          void onRename(normalized)
            .catch((cause) => setError(errorText(cause)))
            .finally(() => {
              submitting.current = false;
              setBusy(false);
            });
        }}
        role="dialog"
      >
        <div className="modal-header">
          <div><p className="eyebrow">RENAME AGENT</p><h3>修改 Agent 名称</h3></div>
          <button aria-label="关闭" disabled={busy} onClick={onCancel} type="button">×</button>
        </div>
        <label className="field">
          <span>显示名称</span>
          <input
            autoFocus
            disabled={busy}
            maxLength={80}
            onChange={(event) => setName(event.target.value)}
            required
            value={name}
          />
        </label>
        <p className="muted-copy">Agent ID、设备凭据和线程绑定不会改变。</p>
        {error && <p className="error-message">{error}</p>}
        <div className="modal-actions">
          <button className="secondary-button" disabled={busy} onClick={onCancel} type="button">取消</button>
          <button className="primary-button" disabled={busy} type="submit">
            {busy ? "保存中…" : "保存名称"}
          </button>
        </div>
      </form>
    </div>
  );
}

function CreateTaskModal({
  agents,
  onClose,
  onCreate,
}: {
  agents: Agent[];
  onClose: () => void;
  onCreate: (title: string, participants: string[]) => Promise<void>;
}) {
  const [title, setTitle] = useState("");
  const [selected, setSelected] = useState<string[]>(
    agents
      .filter((agent) => agent.enabled)
      .slice(0, MAX_TASK_PARTICIPANTS)
      .map((agent) => agent.id),
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submitting = useRef(false);
  return (
    <div className="modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <form
        className="modal-card"
        onSubmit={(event) => {
          event.preventDefault();
          if (submitting.current) return;
          submitting.current = true;
          setBusy(true);
          void onCreate(title.trim(), selected)
            .catch((cause) => setError(errorText(cause)))
            .finally(() => {
              submitting.current = false;
              setBusy(false);
            });
        }}
      >
        <div className="modal-header"><div><p className="eyebrow">NEW CHAT</p><h3>新建会话</h3></div><button onClick={onClose} type="button">×</button></div>
        <label className="field"><span>会话名称</span><input autoFocus maxLength={80} onChange={(event) => setTitle(event.target.value)} placeholder="例如：产品方案讨论" value={title} /></label>
        <fieldset><legend>选择 Agent（{selected.length}/{MAX_TASK_PARTICIPANTS}）</legend>
          {agents.map((agent) => (
            <label className="check-row" key={agent.id}>
              <input
                checked={selected.includes(agent.id)}
                disabled={
                  busy ||
                  (!selected.includes(agent.id) &&
                    selected.length >= MAX_TASK_PARTICIPANTS)
                }
                onChange={(event) => setSelected((current) => event.target.checked ? [...current, agent.id] : current.filter((id) => id !== agent.id))}
                type="checkbox"
              />
              <span>{agent.name || agent.id}<small>{agent.status}</small></span>
            </label>
          ))}
          {agents.length === 0 && <p className="muted-copy">还没有 Agent，也可以先创建空会话。</p>}
        </fieldset>
        {error && <p className="error-message">{error}</p>}
        <div className="modal-actions"><button className="secondary-button" onClick={onClose} type="button">取消</button><button className="primary-button" disabled={busy || !title.trim()} type="submit">创建会话</button></div>
      </form>
    </div>
  );
}

function InviteModal({
  defaultScope,
  onClose,
  onCreate,
  result,
  windowsCommand,
}: {
  defaultScope: "auto" | "local";
  onClose: () => void;
  onCreate: (
    kind: "openclaw" | "codex" | "claude-code" | "hermes",
    name: string,
    scope: "auto" | "local",
  ) => Promise<void>;
  result: string;
  windowsCommand: string;
}) {
  const [kind, setKind] = useState<"openclaw" | "codex" | "claude-code" | "hermes">("openclaw");
  const [name, setName] = useState("OpenClaw");
  const [scope, setScope] = useState(defaultScope);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submitting = useRef(false);
  const labels = { openclaw: "OpenClaw", codex: "Codex", "claude-code": "Claude Code", hermes: "Hermes" };
  return (
    <div className="modal-backdrop" onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <form
        className="modal-card invite-card"
        onSubmit={(event) => {
          event.preventDefault();
          if (submitting.current) return;
          submitting.current = true;
          setBusy(true);
          void onCreate(kind, name.trim() || labels[kind], scope)
            .catch((cause) => setError(errorText(cause)))
            .finally(() => {
              submitting.current = false;
              setBusy(false);
            });
        }}
      >
        <div className="modal-header"><div><p className="eyebrow">PAIR AGENT</p><h3>添加 Agent</h3></div><button onClick={onClose} type="button">×</button></div>
        <div className="kind-grid">
          {(Object.keys(labels) as (keyof typeof labels)[]).map((value) => (
            <button className={kind === value ? "selected" : ""} key={value} onClick={() => { setKind(value); setName(labels[value]); }} type="button">{labels[value]}</button>
          ))}
        </div>
        <label className="field"><span>显示名称</span><input maxLength={80} onChange={(event) => setName(event.target.value)} value={name} /></label>
        <label className="field">
          <span>Agent 运行位置</span>
          <select disabled={busy} value={scope} onChange={(event) => setScope(event.target.value === "local" ? "local" : "auto")}>
            <option value="local">这台电脑（本机）</option>
            <option value="auto">其他电脑（私网）</option>
          </select>
        </label>
        {result && (
          <div className="invite-result">
            <strong>邀请已生成</strong>
            <textarea aria-label="Agent 邀请" readOnly value={result} />
            <button className="secondary-button" onClick={() => void navigator.clipboard.writeText(result).catch(() => setError("复制失败，请手动选择上方内容。"))} type="button">复制邀请</button>
            {windowsCommand && (
              <details>
                <summary>在 Windows 接入</summary>
                <p className="muted-copy">在能访问这台电脑的 Windows PowerShell 中运行，然后回到 t聊批准接入。</p>
                <textarea aria-label="Windows PowerShell 命令" readOnly value={windowsCommand} />
                <button className="secondary-button" onClick={() => void navigator.clipboard.writeText(windowsCommand).catch(() => setError("复制失败，请手动选择上方 Windows 命令。"))} type="button">复制 Windows 命令</button>
              </details>
            )}
          </div>
        )}
        {error && <p className="error-message">{error}</p>}
        <div className="modal-actions"><button className="secondary-button" onClick={onClose} type="button">完成</button><button className="primary-button" disabled={busy} type="submit">{busy ? "生成中…" : "生成邀请"}</button></div>
      </form>
    </div>
  );
}

function OnboardingModal({
  initialLaunchAtLogin,
  onComplete,
}: {
  initialLaunchAtLogin: boolean;
  onComplete: (launchAtLogin: boolean, remoteAgents: boolean) => Promise<void>;
}) {
  const [launchAtLogin, setLaunchAtLoginChoice] = useState(initialLaunchAtLogin);
  const [remoteAgents, setRemoteAgents] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submitting = useRef(false);
  return (
    <div className="modal-backdrop onboarding-backdrop">
      <form
        className="modal-card onboarding-card"
        onSubmit={(event) => {
          event.preventDefault();
          if (submitting.current) return;
          submitting.current = true;
          setBusy(true);
          void onComplete(launchAtLogin, remoteAgents)
            .catch((cause) => setError(errorText(cause)))
            .finally(() => {
              submitting.current = false;
              setBusy(false);
            });
        }}
      >
        <div className="onboarding-logo">t</div>
        <p className="eyebrow">WELCOME TO TLIAO</p>
        <h2>让 t聊 在后台照看你的 Agent</h2>
        <p className="onboarding-copy">
          页面、Hub 和数据都保存在这台 Mac。关闭窗口不会中断 Agent，只有“彻底退出”才会停止本机服务。
        </p>
        <SettingRow
          description="推荐开启。登录后 t聊 会安静地留在菜单栏。"
          disabled={busy}
          label="登录时自动启动"
          onChange={setLaunchAtLoginChoice}
          value={launchAtLogin}
        />
        <SettingRow
          description="默认关闭。开启后只绑定当前可信私网或 Tailscale 地址。"
          disabled={busy}
          label="现在允许其他电脑的 Agent 连接"
          onChange={setRemoteAgents}
          value={remoteAgents}
        />
        <div className="onboarding-data">
          <strong>数据位置</strong>
          <span>Application Support / t聊</span>
          <small>应用升级或普通卸载不会删除消息与配置。</small>
        </div>
        {error && <p className="error-message">{error}</p>}
        <button className="primary-button onboarding-submit" disabled={busy} type="submit">
          {busy ? "正在初始化…" : "进入 t聊"}
        </button>
      </form>
    </div>
  );
}
