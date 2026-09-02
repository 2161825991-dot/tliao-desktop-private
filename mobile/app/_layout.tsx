import { Stack } from "expo-router";
import { StatusBar } from "expo-status-bar";
import { AppProviders } from "@/providers/AppProviders";
import { colors } from "@/theme";
import { AutoUpdateGate } from "@/update/AutoUpdateGate";

export default function RootLayout() {
  return (
    <AppProviders>
      <AutoUpdateGate />
      <StatusBar style="dark" />
      <Stack
        screenOptions={{
          headerStyle: { backgroundColor: colors.surface },
          headerTintColor: colors.text,
          headerShadowVisible: false,
          contentStyle: { backgroundColor: colors.background },
        }}
      >
        <Stack.Screen name="index" options={{ headerShown: false }} />
        <Stack.Screen name="(auth)" options={{ headerShown: false }} />
        <Stack.Screen name="(tabs)" options={{ headerShown: false }} />
        <Stack.Screen name="room/[id]" options={{ title: "聊天" }} />
        <Stack.Screen name="pair" options={{ title: "连接电脑" }} />
      </Stack>
    </AppProviders>
  );
}
