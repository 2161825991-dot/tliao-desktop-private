import { router } from "expo-router";
import { useRef, useState } from "react";
import {
  FlatList,
  Pressable,
  RefreshControl,
  StyleSheet,
  Text,
  View,
} from "react-native";
import {
  AppButton,
  Card,
  EmptyState,
  ErrorNotice,
  Field,
  Screen,
  SectionTitle,
} from "@/components/ui";
import { createMutationId } from "@/ids";
import { sendMobileCommand, syncMobileData, useMobileData } from "@/sync/runtime";
import { colors, radius } from "@/theme";
import type { Room } from "@/types";

export default function RoomsScreen() {
  const [archived, setArchived] = useState(false);
  const [creating, setCreating] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [title, setTitle] = useState("");
  const [selectedAgent, setSelectedAgent] = useState<string | null>(null);
  const creatingRef = useRef(false);
  const active = useMobileData((state) => state.active);
  const syncing = useMobileData((state) => state.syncing);
  const syncError = useMobileData((state) => state.error);
  const projection = useMobileData((state) => state.snapshot);
  const rooms = projection.rooms.filter((room) =>
    archived ? Boolean(room.archived_at) : !room.archived_at,
  );
  const agents = projection.agents;

  const createRoom = async () => {
    if (!active || !title.trim() || creatingRef.current) return;
    creatingRef.current = true;
    setSubmitting(true);
    setError(null);
    const operationId = createMutationId("room.create");
    try {
      await sendMobileCommand({
        version: 1,
        operation_id: operationId,
        type: "room.create",
        sent_at: new Date().toISOString(),
        payload: {
          title: title.trim(),
          agent_ids: selectedAgent ? [selectedAgent] : [],
        },
      });
      setCreating(false);
      setTitle("");
      await syncMobileData();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "会话创建失败");
    } finally {
      setSubmitting(false);
      creatingRef.current = false;
    }
  };

  const renderRoom = ({ item }: { item: Room }) => (
    <Pressable
      accessibilityLabel={`打开会话 ${item.title}`}
      accessibilityRole="button"
      onPress={() =>
        router.push({ pathname: "/room/[id]", params: { id: item.id } })
      }
      style={({ pressed }) => [styles.room, pressed && styles.pressed]}
    >
      <View style={styles.avatar}>
        <Text style={styles.avatarText}>
          {(item.title.trim()[0] || "t").toUpperCase()}
        </Text>
      </View>
      <View style={styles.roomText}>
        <View style={styles.roomTitleLine}>
          <Text numberOfLines={1} style={styles.roomTitle}>
            {item.title}
          </Text>
          {item.unread_count ? (
            <Text style={styles.badge}>{item.unread_count}</Text>
          ) : null}
        </View>
        <Text numberOfLines={1} style={styles.preview}>
          {item.last_message_preview || "暂无消息"}
        </Text>
      </View>
    </Pressable>
  );

  return (
    <Screen>
      <SectionTitle
        action={
          <Pressable onPress={() => setCreating((value) => !value)}>
            <Text style={styles.add}>{creating ? "取消" : "＋ 新会话"}</Text>
          </Pressable>
        }
        title={archived ? "归档会话" : "消息"}
      />
      <View style={styles.filter}>
        <Pressable
          onPress={() => setArchived(false)}
          style={[styles.filterButton, !archived && styles.filterActive]}
        >
          <Text style={!archived ? styles.filterActiveText : styles.filterText}>
            进行中
          </Text>
        </Pressable>
        <Pressable
          onPress={() => setArchived(true)}
          style={[styles.filterButton, archived && styles.filterActive]}
        >
          <Text style={archived ? styles.filterActiveText : styles.filterText}>
            已归档
          </Text>
        </Pressable>
      </View>
      {creating ? (
        <Card>
          <Field
            label="会话名称"
            onChangeText={setTitle}
            placeholder="例如：整理项目周报"
            value={title}
          />
          <Text style={styles.label}>选择Agent（可稍后选择）</Text>
          <View style={styles.chips}>
            {agents.map((agent) => (
              <Pressable
                key={agent.id}
                onPress={() =>
                  setSelectedAgent((current) =>
                    current === agent.id ? null : agent.id,
                  )
                }
                style={[
                  styles.chip,
                  selectedAgent === agent.id && styles.chipActive,
                ]}
              >
                <Text
                  style={
                    selectedAgent === agent.id
                      ? styles.chipActiveText
                      : styles.chipText
                  }
                >
                  {agent.name || agent.id}
                </Text>
              </Pressable>
            ))}
          </View>
          <ErrorNotice
            message={
              error
            }
          />
          <AppButton
            busy={submitting}
            disabled={!title.trim()}
            onPress={() => void createRoom()}
            title="创建会话"
          />
        </Card>
      ) : null}
      <ErrorNotice message={error || syncError} />
      <FlatList
        contentContainerStyle={[
          styles.list,
          !rooms.length && styles.emptyList,
        ]}
        data={rooms}
        keyExtractor={(item) => item.id}
        ListEmptyComponent={
          <EmptyState
            detail={
              archived
                ? "归档的会话会显示在这里。"
                : "创建会话后，即可通过电脑上的真实Agent开始工作。"
            }
            title={syncing ? "正在加载" : active ? "暂无会话" : "尚未连接电脑"}
          />
        }
        refreshControl={
          <RefreshControl
            onRefresh={() =>
              active ? void syncMobileData().catch(() => {}) : router.push("/pair")
            }
            refreshing={syncing}
            tintColor={colors.primary}
          />
        }
        renderItem={renderRoom}
      />
    </Screen>
  );
}

const styles = StyleSheet.create({
  add: { color: colors.primaryDark, fontWeight: "800", fontSize: 15 },
  filter: {
    flexDirection: "row",
    backgroundColor: colors.surfaceMuted,
    borderRadius: radius.sm,
    padding: 4,
  },
  filterButton: { flex: 1, padding: 9, borderRadius: 8, alignItems: "center" },
  filterActive: { backgroundColor: colors.surface },
  filterText: { color: colors.textMuted, fontWeight: "600" },
  filterActiveText: { color: colors.primaryDark, fontWeight: "800" },
  list: { gap: 8, paddingBottom: 20 },
  emptyList: { flexGrow: 1 },
  room: {
    flexDirection: "row",
    alignItems: "center",
    gap: 12,
    backgroundColor: colors.surface,
    borderRadius: radius.md,
    padding: 14,
    borderWidth: 1,
    borderColor: colors.border,
  },
  pressed: { opacity: 0.72 },
  avatar: {
    width: 46,
    height: 46,
    borderRadius: 14,
    alignItems: "center",
    justifyContent: "center",
    backgroundColor: colors.surfaceMuted,
  },
  avatarText: { color: colors.primaryDark, fontWeight: "900", fontSize: 19 },
  roomText: { flex: 1, gap: 5 },
  roomTitleLine: { flexDirection: "row", alignItems: "center", gap: 8 },
  roomTitle: { color: colors.text, fontWeight: "800", fontSize: 16, flex: 1 },
  preview: { color: colors.textMuted, fontSize: 13 },
  badge: {
    backgroundColor: colors.primary,
    color: "#fff",
    borderRadius: 12,
    minWidth: 22,
    textAlign: "center",
    overflow: "hidden",
    paddingHorizontal: 5,
  },
  label: { color: colors.text, fontWeight: "700" },
  chips: { flexDirection: "row", flexWrap: "wrap", gap: 8 },
  chip: {
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: 18,
    paddingHorizontal: 12,
    paddingVertical: 8,
  },
  chipActive: { borderColor: colors.primary, backgroundColor: "#E5F8EE" },
  chipText: { color: colors.textMuted },
  chipActiveText: { color: colors.primaryDark, fontWeight: "700" },
});
