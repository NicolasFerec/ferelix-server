import { flushPromises, mount } from "@vue/test-utils";
import { beforeEach, expect, it, vi } from "vitest";
import { metadata } from "@/api/client";
import ItemMetadataActions from "@/components/ItemMetadataActions.vue";

vi.mock("@/api/client", () => ({ metadata: { get: vi.fn(), refresh: vi.fn() } }));

beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(metadata.get).mockResolvedValue({ id: 1, revision: 7 } as never);
    vi.mocked(metadata.refresh).mockResolvedValue({ id: 12, status: "pending" } as never);
});

function open(kind: "movie" | "series" | "season" | "collection") {
    return mount(ItemMetadataActions, {
        props: { item: { id: 1, kind } as never },
        global: {
            stubs: { Teleport: true, ModalDialog: { template: '<div role="dialog"><slot/><slot name="footer"/></div>' } },
        },
    });
}

it.each(["series", "season", "collection"] as const)("defaults to recursive refresh for a %s", async (kind) => {
    const view = open(kind);
    await view.get('[aria-label="metadata.actions"]').trigger("click");
    await view.get(".fixed button").trigger("click");
    expect(metadata.refresh).not.toHaveBeenCalled();
    expect((view.get('input[type="radio"]').element as HTMLInputElement).checked).toBe(true);
    await view.get('[role="dialog"] .button-primary').trigger("click");
    await flushPromises();
    expect(metadata.refresh).toHaveBeenCalledWith(1, 7, "unlocked", true);
    expect(view.find('[role="dialog"]').exists()).toBe(false);
    view.unmount();
});

it("allows only the selected container to be refreshed", async () => {
    const view = open("season");
    await view.get('[aria-label="metadata.actions"]').trigger("click");
    await view.get(".fixed button").trigger("click");
    await view.findAll('input[type="radio"]')[1].setValue(true);
    await view.get('[role="dialog"] .button-primary').trigger("click");
    await flushPromises();
    expect(metadata.refresh).toHaveBeenCalledWith(1, 7, "unlocked", false);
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
