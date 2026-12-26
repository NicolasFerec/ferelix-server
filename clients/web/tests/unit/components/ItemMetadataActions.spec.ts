import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, expect, it, vi } from "vitest";
import { metadata } from "@/api/client";
import ItemMetadataActions from "@/components/ItemMetadataActions.vue";

vi.mock("@/api/client", () => ({ metadata: { get: vi.fn(), refresh: vi.fn(), detach: vi.fn() } }));

beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(metadata.get).mockResolvedValue({ id: 1, revision: 7, provider_ids: { tmdb: "10" } } as never);
    vi.mocked(metadata.refresh).mockResolvedValue({ id: 12, status: "pending" } as never);
});

function open(kind: "movie" | "series" | "season" | "collection") {
    return mount(ItemMetadataActions, {
        props: { item: { id: 1, kind, provider_ids: { tmdb: "10" } } as never },
        global: {
            stubs: {
                Teleport: { props: ["to"], template: "<slot />" },
                ModalDialog: { template: '<div role="dialog"><slot/><slot name="footer"/></div>' },
            },
        },
    });
}

it.each(["series", "season", "collection"] as const)("refreshes a %s in one click without a dialog", async (kind) => {
    const view = open(kind);
    await view.get('[aria-label="metadata.actions"]').trigger("click");
    await view.get(".fixed button").trigger("click");
    await flushPromises();
    expect(view.find('[role="dialog"]').exists()).toBe(false);
    expect(metadata.refresh).toHaveBeenCalledExactlyOnceWith(1, 7, "unlocked");
    view.unmount();
});

it("exposes movie association correction separately from refresh", async () => {
    const view = open("movie");
    await view.get('[aria-label="metadata.actions"]').trigger("click");
    const association = view.findAll(".fixed button").find((button) => button.text() === "metadata.correctAssociation");
    if (!association) throw new Error("Missing association action");
    await association.trigger("click");
    expect(view.emitted("associate")).toHaveLength(1);
    expect(metadata.refresh).not.toHaveBeenCalled();
    view.unmount();
});

it("offers an initial match for unidentified movies", async () => {
    const view = open("movie");
    await view.setProps({ item: { id: 1, kind: "movie", metadata_status: "needs_identification" } as never });
    await view.get('[aria-label="metadata.actions"]').trigger("click");
    expect(view.text()).toContain("metadata.associate");
    expect(view.text()).not.toContain("metadata.correctAssociation");
    view.unmount();
});

it("queues a refresh without a confirmation message", async () => {
    const view = open("movie");
    await view.get('[aria-label="metadata.actions"]').trigger("click");
    await view.get(".fixed button").trigger("click");
    await flushPromises();
    expect(view.emitted("queued")).toHaveLength(1);
    expect(view.find('[role="status"], [role="alert"]').exists()).toBe(false);
    view.unmount();
});

it("still reports refresh failures", async () => {
    vi.mocked(metadata.refresh).mockRejectedValueOnce({ status: 409 });
    const view = open("movie");
    await view.get('[aria-label="metadata.actions"]').trigger("click");
    await view.get(".fixed button").trigger("click");
    await flushPromises();
    expect(view.get('[role="alert"]').text()).toBe("metadata.conflict");
    expect(view.emitted("queued")).toBeUndefined();
    view.unmount();
});

it.each([
    { ids: {}, label: "metadata.associate", refresh: false },
    { ids: { tmdb: "2344" }, label: "metadata.correctAssociation", refresh: true },
])("offers $label for a collection", async ({ ids, label, refresh }) => {
    const view = open("collection");
    await view.setProps({ item: { id: 1, kind: "collection", provider_ids: ids } as never });
    await view.get('[aria-label="metadata.actions"]').trigger("click");
    expect(view.text().includes("metadata.refresh")).toBe(refresh);
    const action = view.findAll(".fixed button").find((button) => button.text() === label);
    if (!action) throw new Error("Missing collection association action");
    await action.trigger("click");
    expect(view.emitted("associate")).toHaveLength(1);
    view.unmount();
});

it("keeps local analysis available after a deliberate unmatch", async () => {
    const view = open("movie");
    await view.setProps({ item: { id: 1, kind: "movie", provider_ids: {}, association_detached: true } as never });
    await view.get('[aria-label="metadata.actions"]').trigger("click");
    expect(view.findAll(".fixed button").map((b) => b.text())).toEqual(["items.analyzeMovie", "metadata.associate"]);
    view.unmount();
});

it.each(["movie", "series", "collection"] as const)("confirms detaching a %s from the context menu", async (kind) => {
    const view = open(kind);
    async function showDialog() {
        await view.get('[aria-label="metadata.actions"]').trigger("click");
        const actions = view.findAll(".fixed button");
        expect(actions.map((action) => action.text())).toEqual([
            "metadata.refresh",
            ...(kind === "collection" ? [] : [kind === "movie" ? "items.analyzeMovie" : "items.analyzeSeries"]),
            "metadata.correctAssociation",
            "metadata.detach",
        ]);
        await actions[actions.length - 1].trigger("click");
        await flushPromises();
    }
    await showDialog();
    expect(view.get('[role="dialog"]').text()).toContain("metadata.detachHint");
    await view.get('[role="dialog"] .button-secondary').trigger("click");
    expect(metadata.detach).not.toHaveBeenCalled();
    await showDialog();
    await view.get('[role="dialog"] .button-primary').trigger("click");
    await flushPromises();
    expect(metadata.detach).toHaveBeenCalledWith(1, 7);
    expect(view.emitted("detached")).toHaveLength(1);
    expect(view.find('[role="dialog"]').exists()).toBe(false);
    view.unmount();
});

it("does not detach a newer association if the revision changed", async () => {
    vi.mocked(metadata.detach).mockRejectedValue({ status: 409 });
    const view = open("movie");
    await view.get('[aria-label="metadata.actions"]').trigger("click");
    await view.get(".fixed button:last-child").trigger("click");
    await flushPromises();
    await view.get('[role="dialog"] .button-primary').trigger("click");
    await flushPromises();
    expect(view.get('[role="alert"]').text()).toBe("metadata.conflict");
    expect(view.get('[role="dialog"] .button-primary').attributes("disabled")).toBeDefined();
    expect(view.emitted("detached")).toBeUndefined();
    view.unmount();
});
