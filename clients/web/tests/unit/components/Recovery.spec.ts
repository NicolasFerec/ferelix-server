import { flushPromises, mount } from "@vue/test-utils";
import { expect, it, vi } from "vitest";
import { createI18n } from "vue-i18n";
import { auth, recovery } from "@/api/client";
import AdminNotifications from "@/components/AdminNotifications.vue";
import fr from "@/i18n/locales/fr.json";
import LoginView from "@/views/LoginView.vue";

vi.mock("vue-router", () => ({ useRouter: () => ({}), useRoute: () => ({ query: {} }) }));
vi.mock("@/composables/useUser", () => ({ useUser: () => ({}) }));
vi.mock("@/services/accounts", () => ({ accounts: () => [] }));
vi.mock("@/api/client", () => ({
    auth: { login: vi.fn(), checkSetupStatus: vi.fn() },
    recovery: { request: vi.fn(), resolve: vi.fn(), inbox: vi.fn() },
}));
const global = {
    plugins: [createI18n({ legacy: false, locale: "fr", messages: { fr } })],
    stubs: { RouterLink: true, QrLogin: true, ModalDialog: { template: "<section><slot/></section>" } },
};

it("requests help by username without submitting a password", async () => {
    const view = mount(LoginView, { global });
    await view.get("#username").setValue(" Alice ");
    await view.get("#password").setValue("secret");
    await view
        .findAll("button")
        .find((b) => b.text() === fr.recovery.forgot)
        ?.trigger("click");
    expect(view.find("#password").exists()).toBe(false);
    await view.get("form").trigger("submit");
    await flushPromises();
    expect(recovery.request).toHaveBeenCalledWith("Alice");
    expect(view.text()).toContain(fr.recovery.sent);
    view.unmount();
});

it("requires a different password and fills both fields on generation", async () => {
    vi.mocked(auth.login).mockRejectedValueOnce({ status: 428 });
    const view = mount(LoginView, { global });
    await view.get("#username").setValue("Alice");
    await view.get("#password").setValue("temporary");
    await view.get("form").trigger("submit");
    await flushPromises();
    await view
        .findAll("button")
        .find((b) => b.text() === fr.recovery.generate)
        ?.trigger("click");
    const password = view.get<HTMLInputElement>("#replacement").element.value;
    expect(password).toHaveLength(20);
    expect(view.get<HTMLInputElement>("#confirmation").element.value).toBe(password);
    await view.get("form").trigger("submit");
    expect(auth.login).toHaveBeenLastCalledWith("Alice", "temporary", undefined, password);
    view.unmount();
});

it("requires explicit identity confirmation before generating a temporary password", async () => {
    const item = { id: "test", username: "Alice", requested_at: new Date().toISOString(), own_account: false };
    vi.mocked(recovery.inbox).mockResolvedValue({ unraid: false, requests: [item] });
    const view = mount(AdminNotifications, { global });
    await view.get("button").trigger("click");
    await flushPromises();
    await view.get("section .button-primary").trigger("click");
    expect(recovery.resolve).not.toHaveBeenCalled();
    expect(view.text()).toContain(fr.recovery.verify);
    await view.get("section .button-primary").trigger("click");
    await flushPromises();
    const password = view.get("code").text();
    expect(recovery.resolve).toHaveBeenCalledWith("test", password);
    const writeText = vi.fn();
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    await view
        .findAll("button")
        .find((b) => b.text() === fr.recovery.details)
        ?.trigger("click");
    expect(writeText).toHaveBeenCalledWith([location.origin, "Alice", password].join("\n"));
    Reflect.deleteProperty(navigator, "clipboard");
    view.unmount();
});
