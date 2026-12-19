"use client";

export function WorldBookLinks({ mobile = false }) {
  return <><a href="/companion" role={mobile ? "menuitem" : undefined} className="flex min-h-11 items-center rounded-lg px-3 py-2 text-text-secondary hover:bg-hover-bg">虚拟伴侣</a>{["设计", "发布"].map((label, index) => <a key={label}
    href={index ? "/worldbook-publish" : "/worldbook-design"}
    title={`世界书${label}`} role={mobile ? "menuitem" : undefined}
    className="flex min-h-11 items-center rounded-lg px-3 py-2 text-text-secondary hover:bg-hover-bg">
    世界书{label}
  </a>)}</>;
}
