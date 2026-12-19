import { flushPromises, mount } from "@vue/test-utils";
import { afterEach, expect, it, vi } from "vitest";
import { unraid } from "@/api/client";
import UnraidNotifications from "@/components/UnraidNotifications.vue";
import { authorizationLink, beginAuthorization, finishAuthorization, supportsReturn } from "@/services/unraid";

const route = vi.hoisted(() => ({ hash: "#unraid", query: { unraid: "" } }));
vi.mock("vue-router", () => ({ useRoute: () => route, useRouter: () => ({ replace: vi.fn() }) }));
vi.mock("@/api/client", () => ({
    unraid: { status: vi.fn(), start: vi.fn(), finish: vi.fn(), disconnect: vi.fn() },
}));
const nas = "https://nas.example.org:8443";
const status = { detected: true, connected: false, managed: false, nas: "" };
afterEach(() => {
    route.query.unraid = "";
    vi.unstubAllGlobals();
    vi.resetAllMocks();
    sessionStorage.clear();
});

it("limits authorization to notification creation and HTTPS or literal localhost returns", () => {
    for (const origin of ["https://ferelix.example.org", "http://localhost:18659"]) {
        const url = new URL(authorizationLink(nas, origin, "state"));
        expect(url.origin).toBe(nas);
        expect(url.pathname).toBe("/Tools/ApiKeyAuthorize");
        expect(url.searchParams.get("scopes")).toBe("notifications:create_any");
        expect(url.searchParams.get("redirect_uri")).toBe(`${origin}/api/v1/unraid/return`);
        expect(url.searchParams.get("state")).toBe("state");
    }
    for (const origin of ["http://nas.local", "http://192.168.1.5:8659", "http://127.0.0.1"]) {
        expect(supportsReturn(origin)).toBe(false);
        expect(() => authorizationLink(nas, origin, "state")).toThrow();
        expect(new URL(authorizationLink(nas, origin)).searchParams.has("redirect_uri")).toBe(false);
    }
    expect(() => authorizationLink("http://nas", "https://ferelix.example.org", "state")).toThrow();
});

it("provides an SSH tunnel and never asks for the key over LAN HTTP", async () => {
    vi.stubGlobal("location", new URL("http://192.168.1.5:8659"));
    vi.mocked(unraid.status).mockResolvedValue(status);
    const view = mount(UnraidNotifications);
    await flushPromises();
    expect(view.text()).toContain("18659:127.0.0.1:8659");
    expect(view.get("a").attributes("href")).toBe("http://localhost:18659/dashboard/settings#unraid");
    expect(view.find("input").exists()).toBe(false);
    await view.get("button").trigger("click");
    expect(view.findAll("input")).toHaveLength(1);
    expect(view.get("input").attributes("type")).toBe("url");
    await expect(beginAuthorization(nas)).rejects.toThrow();
    expect(unraid.start).not.toHaveBeenCalled();
    view.unmount();
});

it("consumes the verifier only in the returning tab and shows the connection", async () => {
    vi.stubGlobal("location", new URL("https://ferelix.example.org"));
    const frame = document.createElement("iframe");
    document.body.append(frame);
    vi.stubGlobal("sessionStorage", frame.contentWindow?.sessionStorage);
    frame.remove();
    const ticket = { state: "state", verifier: "secret" };
    vi.mocked(unraid.start).mockResolvedValue(ticket);
    expect(await beginAuthorization(nas)).not.toContain("secret");
    vi.mocked(unraid.status)
        .mockResolvedValueOnce(status)
        .mockResolvedValue({ ...status, connected: true, nas });
    vi.mocked(unraid.finish).mockResolvedValue(204);
    route.query.unraid = "return";
    const view = mount(UnraidNotifications);
    await flushPromises();
    expect(unraid.finish).toHaveBeenCalledWith(ticket);
    await expect(finishAuthorization()).rejects.toThrow();
    expect(unraid.status).toHaveBeenCalledTimes(2);
    expect(view.text()).toContain("unraid.connected");
    expect(view.find("input").exists()).toBe(false);
    view.unmount();
});
