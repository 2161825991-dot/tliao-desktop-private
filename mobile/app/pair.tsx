import { CameraView, useCameraPermissions } from "expo-camera";
import { useState } from "react";
import { ScrollView, StyleSheet, Text, View } from "react-native";
import { AppButton, Card, ErrorNotice, Field, Screen } from "@/components/ui";
import { parsePairingQr } from "@/protocol";
import { usePairingStore } from "@/state/pairing";
import { colors, radius } from "@/theme";

export default function PairScreen() {
  const [permission, requestPermission] = useCameraPermissions();
  const [manual, setManual] = useState("");
  const [scanning, setScanning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const qr = usePairingStore((state) => state.qr);
  const setQr = usePairingStore((state) => state.setQr);

  const accept = (value: string) => {
    try {
      setQr(parsePairingQr(value));
      setScanning(false);
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "二维码无效");
    }
  };

  const openScanner = async () => {
    if (!permission?.granted) {
      const next = await requestPermission();
      if (!next.granted) {
        setError("需要相机权限才能扫描二维码，也可以手动粘贴配对内容");
        return;
      }
    }
    setScanning(true);
  };

  return (
    <Screen>
      <ScrollView contentContainerStyle={styles.scroll}>
        <Text style={styles.title}>连接桌面 t聊</Text>
        <Text style={styles.detail}>
          在电脑的 t聊 设置中选择“连接手机”，扫描5分钟内有效的单次二维码。
        </Text>
        {scanning ? (
          <View style={styles.cameraFrame}>
            <CameraView
              barcodeScannerSettings={{ barcodeTypes: ["qr"] }}
              onBarcodeScanned={({ data }) => accept(data)}
              style={StyleSheet.absoluteFill}
            />
          </View>
        ) : (
          <AppButton onPress={() => void openScanner()} title="扫描二维码" />
        )}
        <Card>
          <Field
            hint="仅用于开发诊断；正式使用请扫描桌面端二维码。"
            label="手动粘贴配对内容"
            multiline
            onChangeText={setManual}
            placeholder='{"version":1,"relay_url":"https://…"}'
            value={manual}
          />
          <AppButton
            disabled={!manual.trim()}
            kind="secondary"
            onPress={() => accept(manual)}
            title="解析"
          />
        </Card>
        <ErrorNotice message={error} />
        {qr ? (
          <Card>
            <Text style={styles.success}>二维码校验通过</Text>
            <Text style={styles.item}>Relay：{qr.relay_url}</Text>
            <Text style={styles.item}>配对编号：{qr.pairing_id}</Text>
            <Text style={styles.item}>有效期：{qr.expires_at}</Text>
            <Text style={styles.warning}>
              原生libsodium设备密钥模块接入后，下一步会提交公钥并显示6位对比码。
              当前不会发送伪造密钥或绕过桌面确认。
            </Text>
          </Card>
        ) : null}
      </ScrollView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  scroll: { paddingBottom: 30, gap: 14 },
  title: { color: colors.text, fontSize: 26, fontWeight: "900" },
  detail: { color: colors.textMuted, lineHeight: 22 },
  cameraFrame: {
    height: 320,
    borderRadius: radius.lg,
    overflow: "hidden",
    backgroundColor: "#111",
  },
  success: { color: colors.primaryDark, fontWeight: "900", fontSize: 18 },
  item: { color: colors.text, lineHeight: 21 },
  warning: {
    color: colors.warning,
    lineHeight: 21,
    backgroundColor: "#FFF7E8",
    padding: 10,
    borderRadius: radius.sm,
  },
});
