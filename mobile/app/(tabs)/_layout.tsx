import { Tabs } from "expo-router";
import { Text, type ColorValue } from "react-native";
import { colors } from "@/theme";

function TabIcon({ symbol, color }: { symbol: string; color: ColorValue }) {
  return <Text style={{ color, fontSize: 20 }}>{symbol}</Text>;
}

export default function TabLayout() {
  return (
    <Tabs
      screenOptions={{
        headerStyle: { backgroundColor: colors.surface },
        headerShadowVisible: false,
        tabBarActiveTintColor: colors.primaryDark,
        tabBarInactiveTintColor: colors.textMuted,
        tabBarStyle: { borderTopColor: colors.border },
      }}
    >
      <Tabs.Screen
        name="rooms"
        options={{
          title: "消息",
          tabBarIcon: ({ color }) => <TabIcon color={color} symbol="●" />,
        }}
      />
      <Tabs.Screen
        name="agents"
        options={{
          title: "Agent",
          tabBarIcon: ({ color }) => <TabIcon color={color} symbol="◇" />,
        }}
      />
      <Tabs.Screen
        name="settings"
        options={{
          title: "设置",
          tabBarIcon: ({ color }) => <TabIcon color={color} symbol="⚙" />,
        }}
      />
    </Tabs>
  );
}
