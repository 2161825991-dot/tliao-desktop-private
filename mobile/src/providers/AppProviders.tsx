import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { PropsWithChildren } from "react";
import { useEffect, useState } from "react";
import { useAuthStore } from "@/state/auth";
import {
  hydrateMobileSync,
  syncMobileData,
  useMobileData,
} from "@/sync/runtime";

export function AppProviders({ children }: PropsWithChildren) {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            retry: 1,
            staleTime: 5_000,
            refetchOnReconnect: true,
          },
          mutations: { retry: false },
        },
      }),
  );
  const hydrate = useAuthStore((state) => state.hydrate);
  const hydrated = useAuthStore((state) => state.hydrated);
  const authenticated = useAuthStore((state) => state.authenticated);
  const mobileActive = useMobileData((state) => state.active);

  useEffect(() => {
    void hydrate();
  }, [hydrate]);

  useEffect(() => {
    if (hydrated && authenticated) void hydrateMobileSync();
  }, [authenticated, hydrated]);

  useEffect(() => {
    if (!mobileActive) return;
    const timer = setInterval(() => void syncMobileData().catch(() => {}), 2_000);
    return () => clearInterval(timer);
  }, [mobileActive]);

  return (
    <QueryClientProvider client={queryClient}>
      {children}
    </QueryClientProvider>
  );
}
