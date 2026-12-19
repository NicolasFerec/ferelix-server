import { unraid } from "@/api/client";

const storageKey = "ferelix.unraid.authorization";

export function supportsReturn(origin: string) {
    const url = new URL(origin);
    return url.protocol === "https:" || (url.protocol === "http:" && url.hostname === "localhost");
}

export function authorizationLink(nas: string, origin: string, state?: string) {
    const base = new URL(nas);
    if (
        base.protocol !== "https:" ||
        base.username ||
        base.password ||
        base.pathname !== "/" ||
        base.search ||
        base.hash
    )
        throw new Error("Invalid Unraid address");
    const link = new URL("/Tools/ApiKeyAuthorize", base);
    link.searchParams.set("name", "Ferelix");
    link.searchParams.set("scopes", "notifications:create_any");
    if (state) {
        if (!supportsReturn(origin)) throw new Error("Unsafe return address");
        link.searchParams.set("redirect_uri", new URL("/api/v1/unraid/return", origin).href);
        link.searchParams.set("state", state);
    }
    return link.href;
}

export async function beginAuthorization(nas: string) {
    if (!supportsReturn(location.origin)) throw new Error("Unsafe return address");
    const url = new URL(authorizationLink(nas, location.origin));
    const ticket = await unraid.start(url.origin);
    sessionStorage.setItem(storageKey, JSON.stringify(ticket));
    return authorizationLink(url.origin, location.origin, ticket.state);
}

export async function finishAuthorization() {
    const saved = sessionStorage.getItem(storageKey);
    sessionStorage.removeItem(storageKey);
    if (!saved || !supportsReturn(location.origin)) throw new Error("Expired authorization");
    return unraid.finish(JSON.parse(saved));
}
