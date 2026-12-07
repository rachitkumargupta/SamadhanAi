import type {
  ComplaintAnalysisReviewPage, ComplaintAnalysisStatusRead, ComplaintEventPage,
  ComplaintListPage, ComplaintRead, ComplaintSubmissionRead, CitizenVerificationDecisionRead,
} from '../types';

class ApiClient {
  private token = '';
  setToken(token: string) { this.token = token; }
  isMockMode() { return false; }

  private headers(extra: Record<string,string> = {}, accessSecret?: string): Record<string,string> {
    const result: Record<string,string> = { 'X-Correlation-ID': crypto.randomUUID(), ...extra };
    if (this.token) result.Authorization = `Bearer ${this.token}`;
    if (accessSecret) result['X-Complaint-Access-Token'] = accessSecret;
    return result;
  }
  private async fetchAuthenticated(path: string, init: RequestInit = {}, accessSecret?: string): Promise<Response> {
    const headers = new Headers(this.headers(Object.fromEntries(new Headers(init.headers).entries()), accessSecret));
    const response = await fetch(path, { ...init, headers });
    if (response.status === 401) {
      this.token = '';
      window.dispatchEvent(new Event('samadhan:session-expired'));
    }
    return response;
  }

  private async responseError(response: Response): Promise<Error> {
    const body = await response.json().catch(() => ({}));
    const detail = body.detail ?? body.error;
    return new Error(typeof detail === 'string' ? detail : detail?.message || `Request failed (${response.status})`);
  }

  private async request<T>(path: string, init: RequestInit = {}, accessSecret?: string): Promise<T> {
    const response = await this.fetchAuthenticated(path, init, accessSecret);
    if (!response.ok) {
      throw await this.responseError(response);
    }
    return response.status === 204 ? undefined as T : await response.json() as T;
  }

  private async requestEvidence(path: string, notFoundAsNull = false): Promise<string | null> {
    const response = await this.fetchAuthenticated(path, { cache: 'no-store' });
    if (response.status === 404 && notFoundAsNull) return null;
    if (!response.ok) throw await this.responseError(response);
    return URL.createObjectURL(await response.blob());
  }

  async checkHealth(): Promise<boolean> { try { return (await fetch('/health/live')).ok; } catch { return false; } }

  async submitComplaint(image: File, description?: string, locationText?: string): Promise<ComplaintSubmissionRead> {
    const body = new FormData(); body.append('image', image);
    if (description?.trim()) body.append('description', description.trim());
    if (locationText?.trim()) body.append('location_text', locationText.trim());
    return this.request('/api/v1/complaints', { method: 'POST', body });
  }
  getComplaints(limit=20, offset=0): Promise<ComplaintListPage> { return this.request(`/api/v1/complaints?limit=${limit}&offset=${offset}`); }
  getComplaint(ref: string, secret?: string): Promise<ComplaintRead> { return this.request(`/api/v1/complaints/${encodeURIComponent(ref)}`, {}, secret); }
  getAnalysis(ref: string, secret?: string): Promise<ComplaintAnalysisStatusRead> { return this.request(`/api/v1/complaints/${encodeURIComponent(ref)}/analysis`, {}, secret); }
  getEvents(ref: string, secret?: string): Promise<ComplaintEventPage> { return this.request(`/api/v1/complaints/${encodeURIComponent(ref)}/events`, {}, secret); }
  submitVerificationDecision(ref: string, secret: string, decision: 'confirm'|'dispute', reason?: string): Promise<CitizenVerificationDecisionRead> {
    return this.request(`/api/v1/complaints/${encodeURIComponent(ref)}/verification-decision`, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({decision,reason})}, secret);
  }
  async getCitizenVerificationProof(ref: string, secret: string): Promise<string|null> {
    try { const response=await fetch(`/api/v1/complaints/${encodeURIComponent(ref)}/verification-proof`,{headers:this.headers({},secret),cache:'no-store'}); if(!response.ok)return null; return URL.createObjectURL(await response.blob()); } catch { return null; }
  }
  getReviewQueue(limit=20,offset=0): Promise<ComplaintAnalysisReviewPage> { return this.request(`/api/v1/staff/complaint-analysis/reviews?limit=${limit}&offset=${offset}`); }
  getReviewImageUrl(ref: string): Promise<string|null> {
    return this.requestEvidence(`/api/v1/staff/complaint-analysis/reviews/${encodeURIComponent(ref)}/image`, true);
  }
  getStaffProfile() { return this.request<{staff_id:string;role:string;capabilities:string[];scopes:Array<{scope_type:string;jurisdiction_id:string;ward_id?:string|null;department_id?:string|null}>}>('/api/v1/staff/me'); }
  getAnalysisReviewQueue() { return this.request<{items:any[]}>('/api/v1/staff/complaint-analysis/reviews'); }
  decideAnalysisReview(ref:string,decision:string,reason:string) { return this.request(`/api/v1/staff/complaint-analysis/reviews/${encodeURIComponent(ref)}/decision`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({decision,reason})}); }
  getRoutingQueue() { return this.request<{items:any[]}>('/api/v1/staff/routing-proposals'); }
  getRoutingReferences(jurisdictionId:string,departmentId?:string) { const q=new URLSearchParams({jurisdiction_id:jurisdictionId});if(departmentId)q.set('department_id',departmentId);return this.request<any>(`/api/v1/staff/routing-references?${q}`); }
  decideRouting(id:string,issueId:string,decision:'approve'|'reject',reason:string) { return this.request(`/api/v1/staff/routing-proposals/${id}/decision`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({issue_id:issueId,decision,reason})}); }
  assignRouting(id:string,payload:Record<string,string>) { return this.request(`/api/v1/staff/routing-proposals/${id}/assign`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)}); }
  getOfficerWorklist() { return this.request<{items:any[]}>('/api/v1/staff/officer/complaints'); }
  getOfficerDetail(ref:string) { return this.request<any>(`/api/v1/staff/officer/complaints/${encodeURIComponent(ref)}`); }
  submitResolutionProof(ref:string,image:File) { const body=new FormData();body.append('image',image);return this.request(`/api/v1/staff/complaints/${encodeURIComponent(ref)}/resolution-proof`,{method:'POST',body}); }
  getVerificationQueue() { return this.request<{items:any[]}>('/api/v1/staff/verification-reviews'); }
  getVerificationDetail(ref:string) { return this.request<any>(`/api/v1/staff/verification-reviews/${encodeURIComponent(ref)}`); }
  decideVerification(ref:string,outcome:'confirm_completed'|'return_for_work',reason:string) { return this.request(`/api/v1/staff/verification-reviews/${encodeURIComponent(ref)}/decision`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({outcome,reason})}); }
  async getStaffEvidence(path:string):Promise<string> { return (await this.requestEvidence(path))!; }
  getNotifications() { return this.request<{items:any[]}>('/api/v1/notifications'); }
  getEscalationQueue() { return this.request<{items:any[]}>('/api/v1/staff/monitoring/escalation-jobs'); }
  markNotificationRead(id:string) { return this.request(`/api/v1/notifications/${id}/read`,{method:'PATCH'}); }
  getStaffPrincipals() { return this.request<{items:any[]}>('/api/v1/staff/admin/principals'); }
  createStaffPrincipal(payload:Record<string,unknown>) { return this.request('/api/v1/staff/admin/principals',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)}); }
  setStaffPrincipal(id:string,active:boolean,reason:string) { return this.request(`/api/v1/staff/admin/principals/${id}`,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({active,reason})}); }
  grantStaffCapability(id:string,capability:string,reason:string) { return this.request(`/api/v1/staff/admin/principals/${id}/grants`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({capability,reason})}); }
  revokeStaffCapability(id:string,grantId:string,reason:string) { return this.request(`/api/v1/staff/admin/principals/${id}/grants/${grantId}?reason=${encodeURIComponent(reason)}`,{method:'DELETE'}); }
  addStaffScope(id:string,scope:Record<string,unknown>,reason:string) { const query=new URLSearchParams({reason});return this.request(`/api/v1/staff/admin/principals/${id}/scopes?${query}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(scope)}); }
  revokeStaffScope(id:string,scopeId:string,reason:string) { const query=new URLSearchParams({reason});return this.request(`/api/v1/staff/admin/principals/${id}/scopes/${scopeId}?${query}`,{method:'DELETE'}); }
  getStaffAudit() { return this.request<{items:any[]}>('/api/v1/staff/admin/audit'); }
}
export const api = new ApiClient();
