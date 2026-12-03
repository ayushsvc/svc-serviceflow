export type TicketTypeLike = {
  id: number;
  name: string;
  itil_class: string;
};

export function formatTicketTypeLabel(type: Pick<TicketTypeLike, "name" | "itil_class">): string {
  switch (type.itil_class) {
    case "INCIDENT":
      return "Report an issue · Incident";
    case "REQUEST":
      return "Request a service · Service Request";
    case "PROBLEM":
      return "Report a recurring problem · Problem";
    case "DEMAND":
      return "Submit a demand · Demand Request";
    default:
      return type.name;
  }
}
