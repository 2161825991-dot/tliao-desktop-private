import { useLocalSearchParams } from "expo-router";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  FlatList,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";
import { RelayApiError } from "@/api";
import { ErrorNotice, Screen } from "@/components/ui";
import {
  type QueuedMessage,
  useOfflineQueue,
} from "@/state/offlineQueue";
import { sendMobileCommand, syncMobileData, useMobileData } from "@/sync/runtime";
import { colors, radius } from "@/theme";

export default function ChatScreen() {
  const params = useLocalSearchParams<{ id: string }>();
  const roomId = Array.isArray(params.id) ? params.id[0] : params.id;
  const [draft, setDraft] = useState("");
  const [error, setError] = useState<string | null>(null);
  const submittingRef = useRef(false);
  const queue = useOfflineQueue((state) => state.items);
  const enqueue = useOfflineQueue((state) => state.enqueue);
  const transition = useOfflineQueue((state) => state.transition);
  const syncing = useMobileData((state) => state.syncing);
  const syncError = useMobileData((state) => state.error);
  const messages = useMobileData((state) =>
    state.snapshot.messages.filter((item) => item.room_id === roomId),
  );
  const commandResults = useMobileData(
    (state) => state.snapshot.commandResults,
  );
  const roomQueue = useMemo(
    () => queue.filter((item) => item.roomId === roomId),
    [queue, roomId],
  );

  const deliver = async (item: QueuedMessage) => {
    transition(item.id, "sending");
    try {
      await sendMobileCommand({
        version: 1,
        operation_id: item.idempotencyKey,
        type: "message.send",
        sent_at: item.createdAt,
        payload: {
          room_id: item.roomId,
          content: item.content,
          client_message_id: item.clientMessageId,
        },
      });
      transition(item.id, "queued");
      await syncMobileData();
    } catch (cause) {
      const message =
        cause instanceof Error ? cause.message : "消息发送失败，请重试";
      const shouldQueue =
        !(cause instanceof RelayApiError) || cause.status === 0;
      transition(item.id, shouldQueue ? "queued" : "failed", message);
      setError(message);
    }
  };

  useEffect(() => {
    for (const item of roomQueue) {
      const result = commandResults[item.id];
      if (!result || typeof result !== "object") continue;
      const status = (result as { status?: unknown }).status;
      if (status === "succeeded" && item.status !== "delivered") {
        transition(item.id, "delivered");
      } else if (status === "failed" && item.status !== "failed") {
        const failure = result as { error?: { message?: string } };
        transition(item.id, "failed", failure.error?.message || "电脑执行失败");
      }
    }
  }, [commandResults, roomQueue, transition]);

  const persistedClientIds = useMemo(
    () =>
      new Set(
        messages
          .map((message) => message.client_message_id)
          .filter((value): value is string => Boolean(value)),
      ),
    [messages],
  );

  const send = async () => {
    const content = draft.trim();
    if (!content || !roomId || submittingRef.current) return;
    submittingRef.current = true;
    setDraft("");
    setError(null);
    const item = enqueue(roomId, content);
    try {
      await deliver(item);
    } finally {
      submittingRef.current = false;
    }
  };

  const combined = [
    ...messages.map((message) => ({
      id: message.message_id,
      content: message.content,
      sender: message.sender,
      createdAt: message.created_at,
      status: message.status,
      queue: null as QueuedMessage | null,
    })),
    ...roomQueue.filter((item) => !persistedClientIds.has(item.clientMessageId)).map((item) => ({
      id: item.id,
      content: item.content,
      sender: "user",
      createdAt: item.createdAt,
      status: item.status,
      queue: item,
    })),
  ].sort((left, right) => left.createdAt.localeCompare(right.createdAt));

  return (
    <Screen style={styles.screen}>
      <ErrorNotice
        message={
          error ||
          syncError
        }
      />
      <FlatList
        contentContainerStyle={styles.list}
        data={combined}
        keyExtractor={(item) => item.id}
        onRefresh={() => void syncMobileData().catch(() => {})}
        refreshing={syncing}
        renderItem={({ item }) => {
          const mine = item.sender === "user";
          return (
            <View style={[styles.messageLine, mine && styles.mineLine]}>
              <View style={[styles.bubble, mine && styles.mineBubble]}>
                <Text style={[styles.content, mine && styles.mineContent]}>
                  {item.content}
                </Text>
                <View style={styles.metaLine}>
                  <Text style={[styles.meta, mine && styles.mineMeta]}>
                    {item.status === "queued"
                      ? "等待电脑上线"
                      : item.status === "sending"
                        ? "发送中"
                        : item.status === "failed"
                          ? "发送失败"
                          : item.status === "expired"
                            ? "已过期"
                            : ""}
                  </Text>
                  {item.queue &&
                  ["queued", "failed"].includes(item.queue.status) ? (
                    <Pressable onPress={() => void deliver(item.queue!)}>
                      <Text style={styles.retry}>重试</Text>
                    </Pressable>
                  ) : null}
                </View>
              </View>
            </View>
          );
        }}
      />
      <KeyboardAvoidingView
        behavior={Platform.OS === "ios" ? "padding" : undefined}
      >
        <View style={styles.composer}>
          <TextInput
            accessibilityLabel="消息内容"
            multiline
            onChangeText={setDraft}
            placeholder="输入消息…"
            placeholderTextColor={colors.textMuted}
            style={styles.input}
            value={draft}
          />
          <Pressable
            accessibilityRole="button"
            disabled={!draft.trim()}
            onPress={() => void send()}
            style={[styles.send, !draft.trim() && styles.sendDisabled]}
          >
            <Text style={styles.sendText}>发送</Text>
          </Pressable>
        </View>
      </KeyboardAvoidingView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  screen: { padding: 10 },
  list: { paddingVertical: 10, gap: 10, flexGrow: 1 },
  messageLine: { alignItems: "flex-start" },
  mineLine: { alignItems: "flex-end" },
  bubble: {
    maxWidth: "82%",
    backgroundColor: colors.surface,
    borderRadius: radius.md,
    borderWidth: 1,
    borderColor: colors.border,
    padding: 12,
  },
  mineBubble: { backgroundColor: "#B9F0D1", borderColor: "#92DEB3" },
  content: { color: colors.text, fontSize: 16, lineHeight: 23 },
  mineContent: { color: "#0C4228" },
  metaLine: {
    flexDirection: "row",
    justifyContent: "flex-end",
    gap: 8,
    marginTop: 5,
  },
  meta: { color: colors.textMuted, fontSize: 11 },
  mineMeta: { color: colors.primaryDark },
  retry: { color: colors.danger, fontSize: 11, fontWeight: "700" },
  composer: {
    flexDirection: "row",
    alignItems: "flex-end",
    gap: 9,
    borderTopWidth: 1,
    borderColor: colors.border,
    backgroundColor: colors.background,
    paddingTop: 10,
  },
  input: {
    flex: 1,
    maxHeight: 130,
    minHeight: 46,
    paddingHorizontal: 13,
    paddingVertical: 11,
    backgroundColor: colors.surface,
    borderRadius: radius.md,
    borderWidth: 1,
    borderColor: colors.border,
    color: colors.text,
    fontSize: 16,
  },
  send: {
    minHeight: 46,
    paddingHorizontal: 16,
    borderRadius: radius.md,
    backgroundColor: colors.primary,
    justifyContent: "center",
  },
  sendDisabled: { opacity: 0.45 },
  sendText: { color: "#fff", fontWeight: "800" },
});
