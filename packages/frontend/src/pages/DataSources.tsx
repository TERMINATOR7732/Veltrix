import React, { useEffect, useState, useRef } from 'react';
import { Database, UploadCloud, RefreshCw, CheckCircle, FileText, Cloud, Info } from 'lucide-react';
import { StatusBadge } from '../components/StatusBadge';
import { useAuthStore } from '../auth/useAuthStore';
import { api } from '../api/client';
import { formatBytes, formatIsoDate } from '../utils/formatters';
import { IngestionJob } from '../types';

export const DataSources: React.FC = () => {
  const { activeOrg, isDemoMode } = useAuthStore();
  const orgId = activeOrg?.id || '9d69fedf-aef6-4f16-8367-b2768ce0de39';
  const [jobs, setJobs] = useState<IngestionJob[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [isUploading, setIsUploading] = useState(false);
  const [uploadMessage, setUploadMessage] = useState<string | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [cloudAccountStatus, setCloudAccountStatus] = useState<'UNCHECKED' | 'CONNECTED' | 'ERROR'>('UNCHECKED');
  const [connectedAccount, setConnectedAccount] = useState<{ account_id: string; last_sync_at?: string | null } | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const fetchJobs = async () => {
    setIsLoading(true);
    try {
      const res = await api.ingestion.listJobs(orgId);
      if (res && res.length > 0) {
        setJobs(res);
      } else {
        setJobs([]);
      }
    } catch {
      setJobs([]);
    } finally {
      setIsLoading(false);
    }
  };

  const fetchCloudAccountStatus = async () => {
    if (isDemoMode) {
      setCloudAccountStatus('UNCHECKED');
      setConnectedAccount(null);
      return;
    }
    try {
      // Probe the cloud accounts endpoint to get real connection status.
      // A 200 response with accounts present indicates CONNECTED.
      const accounts = await api.sources.listAccounts(orgId).catch(() => null);
      if (accounts && Array.isArray(accounts) && accounts.length > 0) {
        setCloudAccountStatus('CONNECTED');
        setConnectedAccount(accounts[0]);
      } else if (accounts !== null) {
        // Endpoint reachable but no accounts configured yet.
        setCloudAccountStatus('UNCHECKED');
        setConnectedAccount(null);
      } else {
        setCloudAccountStatus('ERROR');
        setConnectedAccount(null);
      }
    } catch {
      setCloudAccountStatus('ERROR');
      setConnectedAccount(null);
    }
  };

  useEffect(() => {
    fetchJobs();
    fetchCloudAccountStatus();
  }, [orgId]);

  const handleFileSelect = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;

    setIsUploading(true);
    setUploadMessage(`Parsing and validating ${file.name} against FOCUS 1.2 schema...`);
    setUploadError(null);

    try {
      const newJob = await api.ingestion.uploadFile(file, orgId);
      setJobs((prev) => [newJob, ...prev]);
      setUploadMessage(
        `Successfully ingested ${file.name} (${newJob.records_processed.toLocaleString()} FOCUS records). Analytical lakehouse updated.`
      );
      setTimeout(() => setUploadMessage(null), 6000);
    } catch (err: any) {
      setUploadError(`Ingestion failed: ${err.message || 'Validation error'}`);
    } finally {
      setIsUploading(false);
      if (fileInputRef.current) {
        fileInputRef.current.value = '';
      }
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-border-subtle pb-4">
        <div>
          <h1 className="text-xl font-bold text-text-primary tracking-tight">Data Sources & Ingestion</h1>
          <p className="text-xs text-text-secondary mt-0.5">
            Connect IBM Cloud credentials and upload FOCUS 1.2 billing records into the DuckDB analytical lakehouse.
          </p>
        </div>

        <button
          type="button"
          onClick={fetchJobs}
          disabled={isLoading}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded bg-surface border border-border-subtle hover:border-border-strong text-text-primary text-xs font-medium focus-ring transition-colors self-start sm:self-auto"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${isLoading ? 'animate-spin' : ''}`} />
          <span>Refresh Jobs</span>
        </button>
      </div>

      {uploadMessage && (
        <div className="p-3.5 rounded bg-emerald-950/40 border border-emerald-800/50 text-emerald-300 text-xs flex items-center justify-between">
          <div className="flex items-center gap-2">
            <CheckCircle className="w-4 h-4 text-emerald-400 shrink-0" />
            <span>{uploadMessage}</span>
          </div>
          <button type="button" onClick={() => setUploadMessage(null)} className="underline hover:text-emerald-100">
            Dismiss
          </button>
        </div>
      )}

      {uploadError && (
        <div
          className="p-3.5 rounded bg-red-950/40 border border-red-800/50 text-red-300 text-xs flex items-center justify-between"
          data-testid="datasources-upload-error"
        >
          <div className="flex items-center gap-2">
            <span className="font-medium">Upload Error:</span>
            <span>{uploadError}</span>
          </div>
          <button type="button" onClick={() => setUploadError(null)} className="underline hover:text-red-100">
            Dismiss
          </button>
        </div>
      )}

      {/* Cloud Connection Summary */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div className="bg-surface border border-border-subtle rounded-md p-5 space-y-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2">
              <Cloud className="w-5 h-5 text-semantic-info" />
              <h2 className="text-sm font-bold text-text-primary">IBM Cloud Billing Feed</h2>
            </div>
            <StatusBadge
              label={
                isDemoMode
                  ? 'DEMO MODE (LOCAL DAEMON REQUIRED)'
                  : cloudAccountStatus === 'CONNECTED'
                  ? 'CONNECTED'
                  : cloudAccountStatus === 'ERROR'
                  ? 'UNREACHABLE'
                  : 'NOT CONFIGURED'
              }
              variant={
                isDemoMode
                  ? 'warning'
                  : cloudAccountStatus === 'CONNECTED'
                  ? 'verified'
                  : cloudAccountStatus === 'ERROR'
                  ? 'danger'
                  : 'neutral'
              }
              size="sm"
            />
          </div>
          <p className="text-xs text-text-secondary leading-relaxed">
            Direct read-only integration via IBM Cloud Usage Reports v4 API and Resource Controller v2.
            Encrypted with Argon2id-derived keystore keys.
          </p>
          <div className="pt-2 border-t border-border-subtle flex items-center justify-between text-xs text-text-muted font-mono">
            <span>Account: {connectedAccount ? connectedAccount.account_id : 'Not configured'}</span>
            <span>Sync: {connectedAccount?.last_sync_at ? formatIsoDate(connectedAccount.last_sync_at) : connectedAccount ? 'Configured' : 'Inactive'}</span>
          </div>
        </div>

        <div className="bg-surface border border-border-subtle rounded-md p-5 space-y-3 flex flex-col justify-between">
          <div>
            <div className="flex items-center justify-between mb-2">
              <div className="flex items-center gap-2">
                <UploadCloud className="w-5 h-5 text-semantic-verified" />
                <h2 className="text-sm font-bold text-text-primary">FOCUS 1.2 Manual Upload</h2>
              </div>
              <StatusBadge label={isUploading ? 'INGESTING' : 'READY'} variant={isUploading ? 'warning' : 'neutral'} size="sm" />
            </div>
            <p className="text-xs text-text-secondary leading-relaxed">
              Drag and drop standard FOCUS 1.2 CSV billing files. Maximum 100 MB request ceiling enforced (config:
              max_body_size_mb=100) with deterministic UUID-v5 row derivation.
            </p>
          </div>

          <div className="pt-3 border-t border-border-subtle flex items-center justify-between gap-2">
            <input
              type="file"
              ref={fileInputRef}
              accept=".csv"
              onChange={handleFileSelect}
              className="hidden"
            />
            {isDemoMode ? (
              <span className="text-xs text-cyan-300 font-medium flex items-center gap-1.5">
                <Info className="w-3.5 h-3.5 shrink-0" />
                <span>CSV ingestion requires running the local Veltrix daemon.</span>
              </span>
            ) : (
              <button
                type="button"
                disabled={isUploading}
                onClick={() => fileInputRef.current?.click()}
                className="px-3 py-1.5 rounded bg-semantic-info/15 text-semantic-info border border-semantic-info/30 hover:bg-semantic-info/20 text-xs font-semibold focus-ring transition-colors"
              >
                {isUploading ? 'Validating Schema...' : 'Select FOCUS CSV File'}
              </button>
            )}
            <span className="font-mono text-emerald-400 text-xs shrink-0">Zero Cloud Mutation</span>
          </div>
        </div>
      </div>

      {/* Ingestion Activity History */}
      <div className="bg-surface border border-border-subtle rounded-md overflow-hidden">
        <div className="px-4 py-3 border-b border-border-subtle flex items-center justify-between text-xs">
          <span className="font-semibold text-text-primary">Ingestion Job Execution History</span>
          <span className="text-text-muted font-mono">{jobs.length} Jobs Executed</span>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs font-mono" aria-label="Ingestion history table">
            <thead className="bg-surface-sunken border-b border-border-subtle text-text-secondary font-sans font-medium">
              <tr>
                <th scope="col" className="px-4 py-2.5">Job ID</th>
                <th scope="col" className="px-4 py-2.5">File Name</th>
                <th scope="col" className="px-4 py-2.5">Records Processed</th>
                <th scope="col" className="px-4 py-2.5">Data Volume</th>
                <th scope="col" className="px-4 py-2.5">Completed At</th>
                <th scope="col" className="px-4 py-2.5 text-center">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border-subtle text-xs">
              {jobs.map((j) => (
                <tr key={j.job_id} className="hover:bg-surface-elevated">
                  <td className="px-4 py-2 text-semantic-info font-bold">{j.job_id}</td>
                  <td className="px-4 py-2 font-sans font-medium text-text-primary truncate max-w-xs">{j.file_name}</td>
                  <td className="px-4 py-2 text-text-primary font-tabular">{j.records_processed.toLocaleString()}</td>
                  <td className="px-4 py-2 text-text-secondary">{formatBytes(j.bytes_processed)}</td>
                  <td className="px-4 py-2 text-text-muted">{formatIsoDate(j.completed_at)}</td>
                  <td className="px-4 py-2 text-center font-sans">
                    <StatusBadge label={j.status} variant="verified" size="sm" />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
};
