import { getRelayBaseUrl } from "@/config";
import { secureSessionStore } from "@/storage/sessionStore";
import { RelayApiClient } from "./client";

export const api = new RelayApiClient(getRelayBaseUrl(), secureSessionStore);

export * from "./client";
