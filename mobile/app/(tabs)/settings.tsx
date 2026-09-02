import { useQuery } from "@tanstack/react-query";
import { router } from "expo-router";
import { useState } from "react";
import { Alert, Linking, Platform, ScrollView, StyleSheet, Text, View } from "react-native";
import { api } from "@/api";
import { AppButton, Card, ErrorNotice, Screen, SectionTitle } from "@/components/ui";
import { publicLinks } from "@/config";
import { createMutationId } from "@/ids";
import { useAuthStore } from "@/state/auth";
import {
  clearMobileSync,
  destroyCurrentMobileData,
  useMobileData,
} from "@/sync/runtime";
import { colors } from "@/theme";
import {
  beginAndroidUpdate,
  checkForAndroidUpdate,
  type AndroidReleaseManifest,
} from "@/update/appUpdater";

export default function SettingsScreen() {
  const authLogout = useAuthStore((state) => state.logout);
  const realtime = useMobileData((state) => state.realtime);
  const [updateBusy, setUpdateBusy] = useState(false);
  const [availableUpdate, setAvailableUpdate] = useState<AndroidReleaseManifest | null>(null);
  const devices = useQuery({
    queryKey: ["devices"],
    queryFn: ({ signal }) => api.listDevices(signal),
  });

  const logout = () => {
    Alert.alert("退出登录", "本机加密缓存将停止同步，桌面绑定不会被撤销。", [
      { text: "取消", style: "cancel" },
      {
        text: "退出",
        style: "destructive",
        onPress: () =>
          void authLogout().then(() => {
            clearMobileSync();
            router.replace("/(auth)/login");
          }),
      },
    ]);
  };

  const deleteAccount = () => {
    Alert.alert("删除账号及云端数据", "该操作不可撤销，云端密文、设备和登录令牌都会被删除。", [
      { text: "取消", style: "cancel" },
      {
        text: "确认删除",
        style: "destructive",
        onPress: () =>
          void api
            .deleteAccount({ idempotencyKey: createMutationId("account.delete") })
            .then(() => destroyCurrentMobileData())
            .then(() => {
              useAuthStore.setState({ authenticated: false });
              router.replace("/(auth)/login");
            }),
      },
    ]);
  };

  const checkUpdate = async () => {
    if (Platform.OS !== "android" || updateBusy) return;
    setUpdateBusy(true);
    try {
      const { current, release } = await checkForAndroidUpdate();
      setAvailableUpdate(release);
      Alert.alert(
        release ? `可更新到 ${release.version_name}` : "已经是最新版本",
        release?.notes || `当前版本 ${current.versionName}`,
      );
    } catch (error) {
      Alert.alert("检查更新失败", error instanceof Error ? error.message : "请稍后重试");
    } finally {
      setUpdateBusy(false);
    }
  };

  const installUpdate = async () => {
    if (!availableUpdate || updateBusy) return;
    setUpdateBusy(true);
    try {
      await beginAndroidUpdate(availableUpdate);
    } catch (error) {
      Alert.alert("暂时无法更新", error instanceof Error ? error.message : "请稍后重试");
    } finally {
      setUpdateBusy(false);
    }
  };

  return (
    <Screen>
      <ScrollView contentContainerStyle={styles.content}>
        <SectionTitle title="设置" />
        <Card>
          <Text style={styles.heading}>手机与桌面</Text>
          <Text style={styles.detail}>
            实时连接：
            {realtime === "connected"
              ? "已连接"
              : realtime === "connecting"
                ? "连接中（HTTP补拉仍可用）"
                : "未连接（使用HTTP补拉）"}
          </Text>
          <Text style={styles.detail}>绑定新电脑必须扫描桌面端5分钟有效二维码，并在桌面核对6位确认码。</Text>
          <AppButton onPress={() => router.push("/pair")} title="连接桌面 t聊" />
        </Card>
        <Card>
          <Text style={styles.heading}>已绑定设备</Text>
          <ErrorNotice message={devices.error instanceof Error ? devices.error.message : null} />
          {(devices.data || []).map((device) => (
            <View key={device.device_id} style={styles.device}>
              <View style={styles.grow}>
                <Text style={styles.deviceName}>{device.display_name}</Text>
                <Text style={styles.detail}>{device.type} · {device.active ? "正常" : "已撤销"}</Text>
              </View>
            </View>
          ))}
          {!devices.isLoading && !devices.data?.length ? <Text style={styles.detail}>暂无绑定设备</Text> : null}
        </Card>
        <Card>
          <Text style={styles.heading}>应用更新</Text>
          <Text style={styles.detail}>从 t聊 更新服务器获取签名清单，校验APK完整性与应用签名后再交给Android安装。</Text>
          <AppButton busy={updateBusy} kind="secondary" onPress={() => void checkUpdate()} title="检查更新" />
          {availableUpdate ? (
            <AppButton busy={updateBusy} onPress={() => void installUpdate()} title={`安装 ${availableUpdate.version_name}`} />
          ) : null}
        </Card>
        <Card>
          <Text style={styles.heading}>隐私与账号</Text>
          <AppButton kind="secondary" onPress={() => void Linking.openURL(publicLinks.privacy)} title="隐私政策" />
          <AppButton kind="secondary" onPress={() => void Linking.openURL(publicLinks.terms)} title="用户协议" />
          <AppButton kind="secondary" onPress={logout} title="退出登录" />
          <AppButton kind="danger" onPress={deleteAccount} title="删除账号及云端数据" />
        </Card>
      </ScrollView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  content: { gap: 14, paddingBottom: 30 },
  heading: { color: colors.text, fontWeight: "900", fontSize: 17 },
  detail: { color: colors.textMuted, lineHeight: 20 },
  device: { flexDirection: "row", alignItems: "center", gap: 10 },
  grow: { flex: 1 },
  deviceName: { color: colors.text, fontWeight: "700" },
});
