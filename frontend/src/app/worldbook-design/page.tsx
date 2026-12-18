"use client";

import { DesignCatalog as InteractiveStory } from "./DesignCatalog";

export default function WorldBookDesign() {
    return <><nav className="flex items-center justify-between px-5 py-3"><strong>世界书设计</strong><a href="/worldbook-publish">前往发布</a></nav><InteractiveStory /></>;
}
