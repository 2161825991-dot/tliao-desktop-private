import * as SecureStore from "expo-secure-store";

const PRIVATE_KEY = "tliao.mobile.device-private-key.v1";
const DEVICE_ID = "tliao.mobile.device-id.v1";

export const deviceSecrets = {
  getPrivateKey: () => SecureStore.getItemAsync(PRIVATE_KEY),
  setPrivateKey: (value: string) =>
    SecureStore.setItemAsync(PRIVATE_KEY, value, {
      keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
    }),
  getDeviceId: () => SecureStore.getItemAsync(DEVICE_ID),
  setDeviceId: (value: string) =>
    SecureStore.setItemAsync(DEVICE_ID, value, {
      keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
    }),
  async clear() {
    await Promise.all([
      SecureStore.deleteItemAsync(PRIVATE_KEY),
      SecureStore.deleteItemAsync(DEVICE_ID),
    ]);
  },
};
