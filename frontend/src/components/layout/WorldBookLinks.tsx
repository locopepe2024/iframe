"use client";

import { useEffect, useState } from "react";
import { api, getApiKeyIdentity } from "@/lib/api";

export function usePublisherAccess() {
  const [access, setAccess] = useState<"loading" | "allowed" | "denied" | "error">("loading");
  useEffect(() => {
    let active = true;
    const identity = getApiKeyIdentity();
    api.getPlatformPublisher().then(result => {
      if (active && identity === getApiKeyIdentity()) setAccess(result.authorized ? "allowed" : "denied");
    }).catch(() => { if (active) setAccess("error"); });
    return () => { active = false; };
  }, []);
  return access;
}

export function WorldBookLinks({ mobile = false, compact = false }) {
  const access = usePublisherAccess();
  if (access !== "allowed") return null;
  return <>{["设计", "发布"].map((label, index) => <a key={label}
    href={index ? "/worldbook-publish" : "/worldbook-design"}
    title={`世界书${label}`} role={mobile ? "menuitem" : undefined}
    className="flex min-h-11 items-center rounded-lg px-3 py-2 text-text-secondary hover:bg-hover-bg">
    {compact ? label : `世界书${label}`}
  </a>)}</>;
}
