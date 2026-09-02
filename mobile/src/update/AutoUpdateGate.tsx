import { useEffect, useRef } from "react";
import { Alert, Platform } from "react-native";
import { beginAndroidUpdate, checkForAndroidUpdate } from "./appUpdater";

export function AutoUpdateGate() {
  const checked = useRef(false);

  useEffect(() => {
    if (Platform.OS !== "android" || checked.current) return;
    checked.current = true;
    const timer = setTimeout(() => {
      void checkForAndroidUpdate()
        .then(({ release }) => {
          if (!release) return;
          Alert.alert(
            `发现新版本 ${release.version_name}`,
            release.notes || "建议更新到最新版本。",
            [
              ...(release.mandatory
                ? []
                : [{ text: "稍后", style: "cancel" as const }]),
              {
                text: "下载更新",
                onPress: () => {
                  void beginAndroidUpdate(release).catch((error: unknown) => {
                    Alert.alert(
                      "暂时无法更新",
                      error instanceof Error ? error.message : "请稍后重试",
                    );
                  });
                },
              },
            ],
            { cancelable: !release.mandatory },
          );
        })
        .catch(() => {
          // 自动检查失败不阻塞聊天；用户仍可在设置页手动检查并查看错误。
        });
    }, 2_500);
    return () => clearTimeout(timer);
  }, []);

  return null;
}
