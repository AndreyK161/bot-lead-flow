export type CareTab = 'all' | 'planned' | 'queue' | 'referrals' | 'stats' | 'distribution' | 'settings';
export interface CareTask { kind: string; label: string; next_date: string | null }
export interface CareClient {
  id: string; name: string; phone: string; region: string; stage: string; sales_owner: string;
  sales_owner_raw: string; sales_owner_id: string; crm_url: string; do_not_contact: number;
  restriction_reason: string; claimed_by: number | null; claimed_name: string; claimed_until: number;
  task: CareTask; claimed?: boolean; last_call_date?: string | null; last_result?: string | null;
}
export interface CareCall { id: string; call_date: string; result: 'reached' | 'missed' | 'not_called'; employee_name: string; stage_at_call: string; comment: string; previous_contact: number; previous_date: string | null; recommendations: string }
export interface CareReferral { id: string; client_id: string; name: string; phone: string; employee_name: string; given_date: string; status: string; client_name?: string }
export interface CareDetail { client: CareClient; calls: CareCall[]; referrals: CareReferral[]; today: string }
export interface CareList { items: CareClient[]; total: number; next: number | null; owners: string[]; stages: string[]; today: string; sync: { id: string; status: string; records: number; started_at: number; finished_at: number | null; message: string } | null }
export interface CareConfig { today: string; profile: { sales_owner: string; report_group: string; can_confirm: number; distribution_enabled: number }; can_confirm: boolean; periods: number[]; stages: { id: string; name: string }[] }
export interface CareStaff { id: number; telegram_id?: number | null; name: string; bitrix_id: number | null; role: string; active: number; sales_owner: string; report_group: 'main' | 'separate'; distribution_enabled: number; can_confirm: number }
export interface CareStat { employee_id: number; name: string; report_group: string; calls: number; reached: number; missed: number; not_called: number; referrals: number; recommendations_discussed: number }
export interface CareAssignment { employee_id: number; bitrix_id: number; name: string; dates: string[]; count: number }
export interface CareVariant { assignments: CareAssignment[]; spread: number }
export interface CareCalculation { id: string; dates: string[]; stage_ids: string[]; counts: Record<string, number>; variants: CareVariant[]; total: number; has_more: boolean }
export interface CareDistribution { id: string; workday: string; confirmed_at: number; payload: { dates: string[]; stage_ids: string[]; variant: CareVariant } }

export interface CareStats { items: CareStat[]; start: string; end: string; summary?: Record<string, { calls: number; records: number; unique_clients: number; reached: number; referrals: number; overdue: number }>; breakdown?: Record<string, Record<string, Record<string, number>>> }
