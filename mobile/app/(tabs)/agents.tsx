import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  FlatList,
  Pressable,
  RefreshControl,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { api } from "@/api";
import { EmptyState, ErrorNotice, Screen, SectionTitle } from "@/components/ui";
import { createMutationId } from "@/ids";
import { colors, radius } from "@/theme";
import type { Agent } from "@/types";

function isEnabled(agent: Agent) {
  return agent.enabled === true || agent.enabled === 1;
}

export default function AgentsScreen() {
  const queryClient = useQueryClient();
  const agents = useQuery({
    queryKey: ["agents"],
    queryFn: ({ signal }) => api.listAgents(signal),
  });
  const toggle = useMutation({
    mutationFn: ({ agent, enabled }: { agent: Agent; enabled: boolean }) =>
      api.setAgentEnabled(agent.id, enabled, {
        idempotencyKey: createMutationId(
          `agent.${enabled ? "resume" : "pause"}`,
        ),
      }),
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["agents"] });
    },
  });

  return (
    <Screen>
      <SectionTitle title="Agent" />
      <Text style={styles.intro}>
        手机端仅提供状态查看和暂停/恢复。安装、删除、修复和凭据管理须在电脑上完成。
      </Text>
      <ErrorNotice
        message={
          (agents.error instanceof Error ? agents.error.message : null) ||
          (toggle.error instanceof Error ? toggle.error.message : null)
        }
      />
      <FlatList
        contentContainerStyle={[
          styles.list,
          !agents.data?.length && styles.emptyList,
        ]}
        data={agents.data || []}
        keyExtractor={(item) => item.id}
        ListEmptyComponent={
          <EmptyState
            detail="请先在桌面端安装并连接OpenClaw、Codex、Claude Code或Hermes。"
            title={agents.isLoading ? "正在加载" : "暂无Agent"}
          />
        }
        refreshControl={
          <RefreshControl
            onRefresh={() => void agents.refetch()}
            refreshing={agents.isRefetching}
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
                disabled={toggle.isPending}
                onPress={() => toggle.mutate({ agent: item, enabled: !enabled })}
                style={[
                  styles.action,
                  !enabled && styles.actionResume,
                  toggle.isPending && styles.disabled,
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
