"use client";

import { usePublisherAccess } from "@/components/layout/WorldBookLinks";
import { DesignCatalog as InteractiveStory } from "./DesignCatalog";

export default function WorldBookDesign() {
    const access = usePublisherAccess();
    if (access !== "allowed") return <main className="p-6"><a href="/">返回工作区</a>
        <p role="status">{access === "loading" ? "正在核对权限…" : access === "error" ? "权限读取失败，请刷新重试。" : "当前账户没有素材发布权限。"}</p></main>;
    return <><nav className="flex items-center justify-between px-5 py-3"><strong>世界书设计</strong><a href="/worldbook-publish">前往发布</a></nav><InteractiveStory /></>;
}
