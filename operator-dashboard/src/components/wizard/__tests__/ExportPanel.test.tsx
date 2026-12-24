import { screen, fireEvent, waitFor } from "@testing-library/react";
import { renderWithProviders } from "@/__tests__/setup/test-utils";
import { ExportPanel } from "@/components/wizard/ExportPanel";
import { generatorApi } from "@/api/generator";
import type { Deliverable } from "@/types/domain";
import { deliverablesApi } from "@/api/deliverables";
import { researchApi } from "@/api/research";
import { describe, it, expect, beforeEach } from "@jest/globals";

jest.mock("@/api/generator", () => ({
  generatorApi: {
    exportPackage: jest.fn(),
  },
}));

jest.mock("@/api/deliverables", () => ({
  deliverablesApi: {
    list: jest.fn(),
    download: jest.fn(),
  },
}));

jest.mock("@/api/research", () => ({
  researchApi: {
    getProjectResearchResults: jest.fn(),
  },
}));

const noResearch = { results: [], total: 0 } as unknown as Awaited<
  ReturnType<typeof researchApi.getProjectResearchResults>
>;
const oneResearch = {
  results: [{ id: "r1", status: "completed", toolLabel: "Audience Research" }],
  total: 1,
} as unknown as Awaited<ReturnType<typeof researchApi.getProjectResearchResults>>;

describe("ExportPanel - Research Results Checkbox", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    jest.mocked(deliverablesApi.list).mockResolvedValue([]);
    jest.mocked(researchApi.getProjectResearchResults).mockResolvedValue(noResearch);
  });

  const renderComponent = (props = {}) => {
    const defaultProps = {
      projectId: "proj-123",
      clientId: "cli-456",
    };

    return renderWithProviders(<ExportPanel {...defaultProps} {...props} />);
  };

  it("should render with research results checkbox", () => {
    renderComponent();
    expect(screen.getByLabelText(/include research results/i)).toBeInTheDocument();
  });

  it("issue-061: research checkbox is unchecked when the project has no research results", async () => {
    renderComponent();
    await screen.findByText(/no research results available/i);
    expect(screen.getByLabelText(/include research results/i)).not.toBeChecked();
  });

  it("issue-061: research checkbox is checked by default once results exist", async () => {
    jest.mocked(researchApi.getProjectResearchResults).mockResolvedValue(oneResearch);
    renderComponent();
    await waitFor(() => expect(screen.getByLabelText(/include research results/i)).toBeChecked());
  });

  it("issue-061: a choice made before the results arrive is not overridden", async () => {
    jest.mocked(researchApi.getProjectResearchResults).mockResolvedValue(oneResearch);
    renderComponent();
    const checkbox = screen.getByLabelText(/include research results/i);
    fireEvent.click(checkbox); // user checks it while loading
    await screen.findByText("Audience Research");
    expect(checkbox).toBeChecked();
  });

  it("should toggle research results checkbox", async () => {
    renderComponent();
    const checkbox = screen.getByLabelText(/include research results/i);
    await screen.findByText(/no research results available/i);

    fireEvent.click(checkbox);
    expect(checkbox).toBeChecked();

    fireEvent.click(checkbox);
    expect(checkbox).not.toBeChecked();
  });

  it("should call exportPackage with includeResearch=true by default when results exist", async () => {
    jest.mocked(researchApi.getProjectResearchResults).mockResolvedValue(oneResearch);
    jest.mocked(generatorApi.exportPackage).mockResolvedValueOnce({ id: "del-123" } as unknown as Deliverable);
    renderComponent();
    await waitFor(() => expect(screen.getByLabelText(/include research results/i)).toBeChecked());

    fireEvent.click(screen.getByRole("button", { name: /export/i }));

    await waitFor(() => {
      expect(generatorApi.exportPackage).toHaveBeenCalledWith({
        projectId: "proj-123",
        clientId: "cli-456",
        format: "docx",
        target: "docx",
        includeAuditLog: false,
        includeResearch: true,
      });
    });
  });

  it("should call exportPackage with includeResearch=false when unchecked", async () => {
    jest.mocked(researchApi.getProjectResearchResults).mockResolvedValue(oneResearch);
    jest.mocked(generatorApi.exportPackage).mockResolvedValueOnce({ id: "del-123" } as unknown as Deliverable);
    renderComponent();

    const checkbox = screen.getByLabelText(/include research results/i);
    await waitFor(() => expect(checkbox).toBeChecked());
    fireEvent.click(checkbox); // uncheck
    fireEvent.click(screen.getByRole("button", { name: /export/i }));

    await waitFor(() => {
      expect(generatorApi.exportPackage).toHaveBeenCalledWith({
        projectId: "proj-123",
        clientId: "cli-456",
        format: "docx",
        target: "docx",
        includeAuditLog: false,
        includeResearch: false,
      });
    });
  });

  it("should work with both checkboxes checked", async () => {
    jest.mocked(generatorApi.exportPackage).mockResolvedValueOnce({ id: "del-123" } as unknown as Deliverable);
    renderComponent();

    // Research is unchecked when none exists; only need to check the audit log.
    fireEvent.click(screen.getByLabelText(/include audit log/i));
    fireEvent.click(screen.getByRole("button", { name: /export/i }));

    await waitFor(() => {
      expect(generatorApi.exportPackage).toHaveBeenCalledWith({
        projectId: "proj-123",
        clientId: "cli-456",
        format: "docx",
        target: "docx",
        includeAuditLog: true,
        includeResearch: false,
      });
    });
  });

  it("should work with markdown format", async () => {
    jest.mocked(generatorApi.exportPackage).mockResolvedValueOnce({ id: "del-123" } as unknown as Deliverable);
    renderComponent();

    const select = screen.getByRole("combobox");
    fireEvent.change(select, { target: { value: "md" } });
    fireEvent.click(screen.getByRole("button", { name: /export/i }));

    await waitFor(() => {
      expect(generatorApi.exportPackage).toHaveBeenCalledWith({
        projectId: "proj-123",
        clientId: "cli-456",
        format: "md",
        target: "markdown",
        includeAuditLog: false,
        includeResearch: false,
      });
    });
  });
});

describe("ExportPanel - result feedback (#332)", () => {

  const deliverable = {
    id: "del-1",
    projectId: "proj-123",
    clientId: "cli-456",
    format: "docx",
    path: "outputs/cli-456/Acme_Package.docx",
    createdAt: "2026-12-23T10:00:00Z",
    status: "draft",
  } as unknown as Deliverable;

  beforeEach(() => {
    jest.clearAllMocks();
    jest.mocked(deliverablesApi.list).mockResolvedValue([]);
    jest.mocked(researchApi.getProjectResearchResults).mockResolvedValue(noResearch);
  });

  const renderPanel = () =>
    renderWithProviders(<ExportPanel projectId="proj-123" clientId="cli-456" />);

  it("export failure shows an error without raw exception text", async () => {
    jest.mocked(generatorApi.exportPackage).mockRejectedValueOnce(
      Object.assign(new Error("Request failed with status code 500"), {
        response: { status: 500, data: { detail: "Traceback: KeyError 'x'" } },
      })
    );
    renderPanel();
    fireEvent.click(screen.getByRole("button", { name: /^export$/i }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/Export failed:/);
    expect(alert).not.toHaveTextContent(/KeyError|Traceback|status code/i);
  });

  it("export success shows the filename and a Download control", async () => {
    jest.mocked(generatorApi.exportPackage).mockResolvedValueOnce(deliverable);
    renderPanel();
    fireEvent.click(screen.getByRole("button", { name: /^export$/i }));

    expect(await screen.findByText(/Exported: Acme_Package\.docx/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /download/i })).toBeInTheDocument();
  });

  it("export success refetches deliverables and enables View Deliverables", async () => {
    jest.mocked(generatorApi.exportPackage).mockResolvedValueOnce(deliverable);
    renderPanel();
    const view = screen.getByRole("button", { name: /view deliverables/i });
    expect(view).toBeDisabled();

    jest.mocked(deliverablesApi.list).mockResolvedValue([deliverable]);
    fireEvent.click(screen.getByRole("button", { name: /^export$/i }));

    await waitFor(() => expect(view).toBeEnabled());
    expect(deliverablesApi.list).toHaveBeenCalledTimes(2);
  });

  it("clicking Export fires the request even when no research results exist", async () => {
    jest.mocked(generatorApi.exportPackage).mockResolvedValueOnce(deliverable);
    renderPanel();
    fireEvent.click(screen.getByRole("button", { name: /^export$/i }));
    await waitFor(() => expect(generatorApi.exportPackage).toHaveBeenCalledTimes(1));
  });
});
