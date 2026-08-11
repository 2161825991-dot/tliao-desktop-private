import { useRef, useState } from "react";
import {
  FlatList,
  Pressable,
  RefreshControl,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { EmptyState, ErrorNotice, Screen, SectionTitle } from "@/components/ui";
import { createMutationId } from "@/ids";
import { sendMobileCommand, syncMobileData, useMobileData } from "@/sync/runtime";
import { colors, radius } from "@/theme";
import type { Agent } from "@/types";

function isEnabled(agent: Agent) {
  return agent.enabled === true || agent.enabled === 1;
}

export default function AgentsScreen() {
  const active = useMobileData((state) => state.active);
  const syncing = useMobileData((state) => state.syncing);
  const syncError = useMobileData((state) => state.error);
  const agents = useMobileData((state) => state.snapshot.agents);
  const operationRef = useRef(false);
  const [busyAgent, setBusyAgent] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const toggle = async (agent: Agent, enabled: boolean) => {
    if (!active || operationRef.current) return;
    operationRef.current = true;
    setBusyAgent(agent.id);
    setError(null);
    try {
      await sendMobileCommand({
        version: 1,
        operation_id: createMutationId(
          `agent.${enabled ? "resume" : "pause"}`,
        ),
        type: enabled ? "agent.resume" : "agent.pause",
        sent_at: new Date().toISOString(),
        payload: { agent_id: agent.id },
      });
      await syncMobileData();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Agent操作失败");
    } finally {
      setBusyAgent(null);
      operationRef.current = false;
    }
  };

  return (
    <Screen>
      <SectionTitle title="Agent" />
      <Text style={styles.intro}>
        手机端仅提供状态查看和暂停/恢复。安装、删除、修复和凭据管理须在电脑上完成。
      </Text>
      <ErrorNotice
        message={
          error || syncError
        }
      />
      <FlatList
        contentContainerStyle={[
          styles.list,
          !agents.length && styles.emptyList,
        ]}
        data={agents}
        keyExtractor={(item) => item.id}
        ListEmptyComponent={
          <EmptyState
            detail="请先在桌面端安装并连接OpenClaw、Codex、Claude Code或Hermes。"
            title={syncing ? "正在加载" : active ? "暂无Agent" : "尚未连接电脑"}
          />
        }
        refreshControl={
          <RefreshControl
            onRefresh={() => void syncMobileData().catch(() => {})}
            refreshing={syncing}
            tintColor={colors.primary}
          />
        }
        renderItem={({ item }) => {
          const enabled = isEnabled(item);
          return (
            <View style={styles.row}>
              <View
                style={[
                  styles.statusDot,
                  item.status === "online" && styles.online,
                  !enabled && styles.paused,
                ]}
              />
              <View style={styles.info}>
                <Text style={styles.name}>{item.name || item.id}</Text>
                <Text style={styles.detail}>
                  {enabled ? item.status : "paused"}
                  {item.last_seen_at ? ` · ${item.last_seen_at}` : ""}
                </Text>
              </View>
              <Pressable
                accessibilityRole="button"
                disabled={Boolean(busyAgent)}
                onPress={() => void toggle(item, !enabled)}
                style={[
                  styles.action,
                  !enabled && styles.actionResume,
                  busyAgent === item.id && styles.disabled,
                ]}
              >
                <Text
                  style={[
                    styles.actionText,
                    !enabled && styles.actionResumeText,
                  ]}
                >
                  {enabled ? "暂停" : "恢复"}
                </Text>
              </Pressable>
            </View>
          );
        }}
      />
    </Screen>
  );
}

const styles = StyleSheet.create({
  intro: { color: colors.textMuted, lineHeight: 21 },
  list: { gap: 10, paddingBottom: 20 },
  emptyList: { flexGrow: 1 },
  row: {
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    padding: 15,
    backgroundColor: colors.surface,
    borderRadius: radius.md,
    borderWidth: 1,
    borderColor: colors.border,
  },
  statusDot: {
    width: 10,
    height: 10,
    borderRadius: 5,
    backgroundColor: colors.textMuted,
  },
  online: { backgroundColor: colors.primary },
  paused: { backgroundColor: colors.warning },
  info: { flex: 1, gap: 4 },
  name: { color: colors.text, fontWeight: "800", fontSize: 16 },
  detail: { color: colors.textMuted, fontSize: 12 },
  action: {
    borderColor: colors.border,
    borderWidth: 1,
    borderRadius: 9,
    paddingHorizontal: 14,
    paddingVertical: 9,
  },
  actionResume: { borderColor: colors.primary, backgroundColor: "#E6F9EF" },
  actionText: { color: colors.textMuted, fontWeight: "700" },
  actionResumeText: { color: colors.primaryDark },
  disabled: { opacity: 0.5 },
});
