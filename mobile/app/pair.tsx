import { CameraView, useCameraPermissions } from "expo-camera";
import { useMutation, useQuery } from "@tanstack/react-query";
import { router } from "expo-router";
import { useEffect, useRef, useState } from "react";
import { Platform, ScrollView, StyleSheet, Text, View } from "react-native";
import { api } from "@/api";
import { AppButton, Card, ErrorNotice, Field, Screen } from "@/components/ui";
import { secureCore } from "@/crypto/secureCore";
import { createMutationId } from "@/ids";
import { parsePairingQr } from "@/protocol";
import { usePairingStore } from "@/state/pairing";
import { activateMobileSync, syncMobileData } from "@/sync/runtime";
import { colors, radius } from "@/theme";

export default function PairScreen() {
  const [permission, requestPermission] = useCameraPermissions();
  const [manual, setManual] = useState("");
  const [scanning, setScanning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const qr = usePairingStore((state) => state.qr);
  const claim = usePairingStore((state) => state.claim);
  const workspace = usePairingStore((state) => state.workspace);
  const setQr = usePairingStore((state) => state.setQr);
  const setClaim = usePairingStore((state) => state.setClaim);
  const setWorkspace = usePairingStore((state) => state.setWorkspace);
  const resetPairing = usePairingStore((state) => state.reset);
  const claimKey = useRef<{ pairingId: string; key: string } | null>(null);
  const activated = useRef(false);

  const accept = (value: string) => {
    try {
      resetPairing();
      claimKey.current = null;
      activated.current = false;
      setQr(parsePairingQr(value));
      setScanning(false);
      setError(null);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "二维码无效");
    }
  };

  const claimPairing = useMutation({
    mutationFn: async () => {
      if (!qr) throw new Error("请先扫描电脑上的配对二维码");
      const identity = await secureCore.ensureDeviceIdentity();
      if (claimKey.current?.pairingId !== qr.pairing_id) {
        claimKey.current = {
          pairingId: qr.pairing_id,
          key: createMutationId("pairing.claim"),
        };
      }
      const result = await api.claimPairing(
        qr,
        {
          deviceId: identity.deviceId,
          displayName: Platform.OS === "ios" ? "我的 iPhone" : "我的 Android",
          signingPublicKey: identity.signingPublicKey,
          encryptionPublicKey: identity.encryptionPublicKey,
        },
        { idempotencyKey: claimKey.current.key },
      );
      const key = await secureCore.derivePairingKey({
        workspaceId: result.workspace_id,
        hubDeviceId: result.hub_device_id,
        mobileDeviceId: identity.deviceId,
        peerEncryptionPublicKey: qr.hub_public_key,
        peerSigningPublicKey: qr.hub_signing_public_key,
      });
      const nextWorkspace = {
        workspaceId: result.workspace_id,
        hubDeviceId: result.hub_device_id,
        mobileDeviceId: identity.deviceId,
        keyId: key.keyId,
      };
      setClaim(result);
      setWorkspace(nextWorkspace);
      return result;
    },
  });

  const activation = useQuery({
    queryKey: ["pairing-device-active", claim?.pairing_id],
    enabled: Boolean(claim && workspace),
    queryFn: ({ signal }) => api.listDevices(signal),
    refetchInterval: (query) => {
      const items = query.state.data || [];
      return items.some(
        (item) => item.device_id === workspace?.mobileDeviceId && item.active,
      )
        ? false
        : 1_500;
    },
  });
  const isActive = Boolean(
    activation.data?.some(
      (item) => item.device_id === workspace?.mobileDeviceId && item.active,
    ),
  );

  useEffect(() => {
    if (!isActive || !workspace || activated.current) return;
    activated.current = true;
    void activateMobileSync(workspace)
      .then((result) => {
        if (!result) return;
        return syncMobileData();
      })
      .catch((cause) => {
        activated.current = false;
        setError(cause instanceof Error ? cause.message : "首次同步失败");
      });
  }, [isActive, workspace]);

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
        {qr ? (
          <Card>
            <Text style={styles.success}>二维码校验通过</Text>
            <Text style={styles.item}>Relay：{qr.relay_url}</Text>
            <Text style={styles.item}>配对编号：{qr.pairing_id}</Text>
            <Text style={styles.item}>有效期：{qr.expires_at}</Text>
            <Text style={styles.warning}>
              手机私钥不会离开系统安全存储。提交后请核对手机与电脑显示的6位数字，
              并且只在电脑端确认。
            </Text>
            {!claim ? (
              <AppButton
                busy={claimPairing.isPending}
                onPress={() => claimPairing.mutate()}
                title="提交公钥并开始配对"
              />
            ) : (
              <>
                <Text style={styles.code}>{claim.comparison_code}</Text>
                <Text style={styles.item}>
                  {isActive ? "桌面已确认，安全连接已建立" : "等待桌面确认…"}
                </Text>
                {isActive ? (
                  <AppButton
                    onPress={() => router.replace("/(tabs)/rooms")}
                    title="进入 t聊"
                  />
                ) : null}
              </>
            )}
          </Card>
        ) : null}
        <ErrorNotice
          message={
            error ||
            (claimPairing.error instanceof Error
              ? claimPairing.error.message
              : null) ||
            (activation.error instanceof Error ? activation.error.message : null)
          }
        />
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
  code: {
    color: colors.text,
    fontSize: 34,
    fontWeight: "900",
    letterSpacing: 8,
    textAlign: "center",
  },
  warning: {
    color: colors.warning,
    lineHeight: 21,
    backgroundColor: "#FFF7E8",
    padding: 10,
    borderRadius: radius.sm,
  },
});
