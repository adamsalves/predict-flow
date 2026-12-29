import type { components } from '../../../types/api-schema';

type DataOrigin = components['schemas']['DataOrigin'];
type ActionDecision = components['schemas']['ActionDecision'];
type ActionStatus = components['schemas']['ActionStatus'];
type ActionType = components['schemas']['ActionType'];
type ActionEventType = components['schemas']['ActionEventType'];

/** Visual tone of a chip/badge, mapped to the global `.app-badge-*` classes. */
export type BadgeTone = 'slate' | 'success' | 'warning' | 'danger' | 'info' | 'primary';

/** One pt-BR display label plus the badge tone it renders with. */
export interface BadgeLabel {
  label: string;
  tone: BadgeTone;
  /** Pulsing dot for the "live" (prospective) provenance badge. */
  live?: boolean;
}

/**
 * pt-BR labels of the 19 contract features (ADR-0013, issue #25 D8). The map
 * is total over the feature contract: unknown names fall back to the raw
 * feature name in the UI. The raw name is always rendered next to the label.
 */
export const FEATURE_LABELS: Record<string, string> = {
  gender: 'Gênero',
  SeniorCitizen: 'Sênior (65+)',
  Partner: 'Parceiro(a)',
  Dependents: 'Dependentes',
  tenure: 'Tempo de casa',
  PhoneService: 'Telefone',
  MultipleLines: 'Múltiplas linhas',
  InternetService: 'Internet',
  OnlineSecurity: 'Segurança online',
  OnlineBackup: 'Backup online',
  DeviceProtection: 'Proteção de dispositivo',
  TechSupport: 'Suporte técnico',
  StreamingTV: 'TV streaming',
  StreamingMovies: 'Filmes streaming',
  Contract: 'Contrato',
  PaperlessBilling: 'Fatura sem papel',
  PaymentMethod: 'Pagamento',
  MonthlyCharges: 'Mensalidade',
  TotalCharges: 'Total faturado',
};

/** Total map over the DataOrigin enum: provenance is never rendered raw. */
export const ORIGIN_LABEL: Record<DataOrigin, BadgeLabel> = {
  demo_backfill: { label: 'histórico (demo/backfill)', tone: 'slate' },
  demo_import: { label: 'demo (importação)', tone: 'slate' },
  historical_test: { label: 'histórico (demo/backfill)', tone: 'slate' },
  prospective: { label: 'prospectivo (ao vivo)', tone: 'info', live: true },
};

/** pt-BR labels of the action decision enum (total over the enum). */
export const DECISION_LABEL: Record<ActionDecision, string> = {
  direct: 'Direta',
  accepted: 'Aceita (sugestão)',
  adjusted: 'Ajustada',
  rejected: 'Rejeitada',
  manual_review: 'Revisão manual',
};

/** Total map over the action status enum, each with its badge tone. */
export const STATUS_LABEL: Record<ActionStatus, BadgeLabel> = {
  planned: { label: 'Planejada', tone: 'info' },
  done: { label: 'Concluída', tone: 'success' },
  cancelled: { label: 'Cancelada', tone: 'slate' },
  failed: { label: 'Falhou', tone: 'danger' },
};

/** Total map over the action type enum. */
export const ACTION_TYPE_LABEL: Record<ActionType, string> = {
  call: 'Ligação',
  email: 'E-mail',
  offer_discount: 'Desconto no plano',
  plan_change: 'Troca de plano',
};

/** pt-BR labels of the append-only history event kinds (total over the enum). */
export const ACTION_EVENT_TYPE_LABEL: Record<ActionEventType, string> = {
  created: 'Criação',
  updated: 'Atualização',
  status_changed: 'Mudança de status',
};

/**
 * Risk band chip (issue #25): `high` warns, `low` confirms, `null` renders
 * nothing and an unknown free-string band renders raw with the slate tone —
 * the band is a free string in the contract, so the fallback is honest.
 */
export function bandChip(band: string | null): BadgeLabel | null {
  if (band === null) {
    return null;
  }
  if (band === 'high') {
    return { label: 'banda alta', tone: 'warning' };
  }
  if (band === 'low') {
    return { label: 'banda baixa', tone: 'success' };
  }
  return { label: band, tone: 'slate' };
}

/** Feature label lookup: unknown contract features render their raw name. */
export function featureLabel(feature: string): string {
  return FEATURE_LABELS[feature] ?? feature;
}
