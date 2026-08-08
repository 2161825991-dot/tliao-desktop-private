import type { PropsWithChildren, ReactNode } from "react";
import {
  ActivityIndicator,
  Pressable,
  SafeAreaView,
  StyleSheet,
  Text,
  TextInput,
  type TextInputProps,
  View,
  type ViewStyle,
} from "react-native";
import { colors, radius } from "@/theme";

export function Screen({
  children,
  style,
}: PropsWithChildren<{ style?: ViewStyle }>) {
  return (
    <SafeAreaView style={[styles.screen, style]}>
      <View style={styles.screenContent}>{children}</View>
    </SafeAreaView>
  );
}

export function Card({ children }: PropsWithChildren) {
  return <View style={styles.card}>{children}</View>;
}

export function AppButton({
  title,
  onPress,
  busy = false,
  disabled = false,
  kind = "primary",
}: {
  title: string;
  onPress(): void;
  busy?: boolean;
  disabled?: boolean;
  kind?: "primary" | "secondary" | "danger";
}) {
  const isDisabled = busy || disabled;
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityState={{ disabled: isDisabled, busy }}
      disabled={isDisabled}
      onPress={onPress}
      style={({ pressed }) => [
        styles.button,
        kind === "secondary" && styles.buttonSecondary,
        kind === "danger" && styles.buttonDanger,
        isDisabled && styles.buttonDisabled,
        pressed && !isDisabled && styles.buttonPressed,
      ]}
    >
      {busy ? (
        <ActivityIndicator color={kind === "secondary" ? colors.text : "#fff"} />
      ) : (
        <Text
          style={[
            styles.buttonText,
            kind === "secondary" && styles.buttonSecondaryText,
          ]}
        >
          {title}
        </Text>
      )}
    </Pressable>
  );
}

export function Field({
  label,
  hint,
  ...props
}: TextInputProps & { label: string; hint?: string }) {
  return (
    <View style={styles.field}>
      <Text style={styles.label}>{label}</Text>
      <TextInput
        {...props}
        accessibilityLabel={label}
        placeholderTextColor={colors.textMuted}
        style={[styles.input, props.multiline && styles.multiline, props.style]}
      />
      {hint ? <Text style={styles.hint}>{hint}</Text> : null}
    </View>
  );
}

export function SectionTitle({
  title,
  action,
}: {
  title: string;
  action?: ReactNode;
}) {
  return (
    <View style={styles.sectionTitle}>
      <Text style={styles.heading}>{title}</Text>
      {action}
    </View>
  );
}

export function ErrorNotice({ message }: { message?: string | null }) {
  if (!message) return null;
  return (
    <View accessibilityRole="alert" style={styles.errorBox}>
      <Text style={styles.errorText}>{message}</Text>
    </View>
  );
}

export function EmptyState({
  title,
  detail,
}: {
  title: string;
  detail: string;
}) {
  return (
    <View style={styles.empty}>
      <Text style={styles.emptyTitle}>{title}</Text>
      <Text style={styles.emptyDetail}>{detail}</Text>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: { flex: 1, backgroundColor: colors.background },
  screenContent: { flex: 1, padding: 18, gap: 14 },
  card: {
    backgroundColor: colors.surface,
    borderColor: colors.border,
    borderRadius: radius.md,
    borderWidth: 1,
    padding: 16,
    gap: 12,
  },
  button: {
    minHeight: 48,
    borderRadius: radius.sm,
    backgroundColor: colors.primary,
    justifyContent: "center",
    alignItems: "center",
    paddingHorizontal: 18,
  },
  buttonSecondary: {
    backgroundColor: colors.surface,
    borderColor: colors.border,
    borderWidth: 1,
  },
  buttonDanger: { backgroundColor: colors.danger },
  buttonDisabled: { opacity: 0.5 },
  buttonPressed: { opacity: 0.78 },
  buttonText: { color: "#fff", fontSize: 16, fontWeight: "700" },
  buttonSecondaryText: { color: colors.text },
  field: { gap: 7 },
  label: { color: colors.text, fontWeight: "700", fontSize: 14 },
  input: {
    minHeight: 48,
    borderRadius: radius.sm,
    borderColor: colors.border,
    borderWidth: 1,
    backgroundColor: colors.surface,
    paddingHorizontal: 14,
    color: colors.text,
    fontSize: 16,
  },
  multiline: {
    minHeight: 100,
    paddingTop: 12,
    textAlignVertical: "top",
  },
  hint: { color: colors.textMuted, fontSize: 12, lineHeight: 18 },
  sectionTitle: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
  },
  heading: { color: colors.text, fontSize: 24, fontWeight: "800" },
  errorBox: {
    borderRadius: radius.sm,
    backgroundColor: "#FDEDED",
    padding: 12,
  },
  errorText: { color: colors.danger, lineHeight: 20 },
  empty: { flex: 1, alignItems: "center", justifyContent: "center", padding: 28 },
  emptyTitle: { color: colors.text, fontSize: 18, fontWeight: "700" },
  emptyDetail: {
    color: colors.textMuted,
    marginTop: 8,
    textAlign: "center",
    lineHeight: 21,
  },
});
