import { useEffect, useState } from "react";
import { KeyboardAvoidingView, Platform, StyleSheet, Text } from "react-native";
import { router } from "expo-router";
import { AppButton, Card, ErrorNotice, Field, Screen } from "@/components/ui";
import { useAuthStore } from "@/state/auth";
import { colors } from "@/theme";

export default function LoginScreen() {
  const [email, setEmail] = useState("");
  const [code, setCode] = useState("");
  const [codeSent, setCodeSent] = useState(false);
  const [cooldown, setCooldown] = useState(0);
  const busy = useAuthStore((state) => state.busy);
  const error = useAuthStore((state) => state.error);
  const requestCode = useAuthStore((state) => state.requestCode);
  const verify = useAuthStore((state) => state.verify);

  useEffect(() => {
    if (cooldown <= 0) return;
    const timer = setInterval(
      () => setCooldown((value) => Math.max(0, value - 1)),
      1000,
    );
    return () => clearInterval(timer);
  }, [cooldown > 0]);

  const sendCode = async () => {
    const seconds = await requestCode(email.trim().toLowerCase());
    setCooldown(seconds);
    setCodeSent(true);
  };

  const signIn = async () => {
    await verify(email.trim().toLowerCase(), code.trim());
    router.replace("/rooms");
  };

  return (
    <Screen>
      <KeyboardAvoidingView
        behavior={Platform.OS === "ios" ? "padding" : undefined}
        style={styles.container}
      >
        <Text style={styles.logo}>t</Text>
        <Text style={styles.title}>登录 t聊</Text>
        <Text style={styles.subtitle}>
          使用邮箱验证码登录。验证码10分钟有效，只能使用一次。
        </Text>
        <Card>
          <Field
            autoCapitalize="none"
            autoComplete="email"
            keyboardType="email-address"
            label="邮箱"
            onChangeText={setEmail}
            placeholder="name@example.com"
            value={email}
          />
          {codeSent ? (
            <Field
              autoComplete="one-time-code"
              keyboardType="number-pad"
              label="验证码"
              maxLength={6}
              onChangeText={setCode}
              placeholder="输入邮件中的验证码"
              value={code}
            />
          ) : null}
          <ErrorNotice message={error} />
          {codeSent ? (
            <>
              <AppButton
                busy={busy}
                disabled={code.trim().length !== 6}
                onPress={() => void signIn()}
                title="登录"
              />
              <Text style={styles.cooldown}>
                {cooldown > 0
                  ? `若未收到邮件，请在 ${cooldown} 秒后重试。`
                  : "未收到邮件？可以重新获取验证码。"}
              </Text>
              <AppButton
                disabled={cooldown > 0 || busy}
                kind="secondary"
                onPress={() => void sendCode()}
                title="重新获取验证码"
              />
            </>
          ) : (
            <AppButton
              busy={busy}
              disabled={!email.includes("@")}
              onPress={() => void sendCode()}
              title="获取验证码"
            />
          )}
        </Card>
      </KeyboardAvoidingView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, justifyContent: "center", gap: 12 },
  logo: {
    alignSelf: "center",
    width: 72,
    height: 72,
    borderRadius: 22,
    backgroundColor: colors.primary,
    color: "#fff",
    textAlign: "center",
    fontSize: 52,
    fontWeight: "800",
    lineHeight: 72,
  },
  title: {
    color: colors.text,
    fontSize: 30,
    fontWeight: "900",
    textAlign: "center",
  },
  subtitle: {
    color: colors.textMuted,
    textAlign: "center",
    lineHeight: 21,
    marginBottom: 14,
  },
  cooldown: { color: colors.textMuted, fontSize: 12, textAlign: "center" },
});
