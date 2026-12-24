import { AlertCircle, Plus, Zap } from 'lucide-react';
import { usePersistedSettings } from '@/hooks/usePersistedSettings';
import { SettingsActions } from './SettingsActions';
import { BROWSER_ONLY_NOTE } from './browserOnlyNote';

/** Settings section name the workflow rule settings are saved under. */
const WORKFLOWS_SECTION = 'workflows';

/** Defaults for the persisted workflow settings. */
const WORKFLOW_DEFAULTS = { survey_enabled: true, survey_days_delay: 14 };

interface WorkflowRule {
  id: string;
  name: string;
  trigger: string;
  action: string;
  enabled: boolean;
  config?: { daysDelay?: number };
}

/**
 * Settings -> Workflows. The rule's switch and delay are drafted and persisted with
 * Save Changes (Bug #317: Save used to send nothing and revert on reload).
 */
export function WorkflowsTab() {
  const { values, setValue, isDirty, save, reset } = usePersistedSettings(
    WORKFLOWS_SECTION,
    WORKFLOW_DEFAULTS,
  );
  const workflowRules: WorkflowRule[] = [
    {
      id: '2',
      name: 'Send client satisfaction survey',
      trigger: 'Days after delivery',
      action: 'Email satisfaction survey',
      enabled: values.survey_enabled,
      config: { daysDelay: values.survey_days_delay },
    },
  ];

  return (
    <div className="space-y-4">
      <div className="rounded-lg border border-primary-200 dark:border-primary-700 bg-primary-50 dark:bg-primary-900/20 p-4">
        <div className="flex gap-2">
          <AlertCircle className="h-4 w-4 text-primary-600 dark:text-primary-400 flex-shrink-0 mt-0.5" />
          <div>
            <p className="text-sm font-medium text-primary-900 dark:text-primary-100">Workflow Automation</p>
            <p className="text-sm text-primary-700 dark:text-primary-300 mt-1">Automate repetitive tasks with custom workflow rules.</p>
            <p className="text-sm text-primary-700 dark:text-primary-300 mt-1">{BROWSER_ONLY_NOTE}</p>
          </div>
        </div>
      </div>

      {workflowRules.map(rule => (
        <div key={rule.id} className="rounded-lg border border-neutral-200 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6">
          <div className="space-y-4">
            <div className="flex items-center justify-between">
              <h2 className="text-lg font-semibold text-neutral-900 dark:text-neutral-100">{rule.name}</h2>
              <label className="relative inline-flex cursor-pointer items-center">
                <input type="checkbox" checked={rule.enabled} aria-label={`Enable: ${rule.name}`} onChange={e => setValue('survey_enabled', e.target.checked)} className="peer sr-only" />
                <div className="peer h-6 w-11 rounded-full bg-neutral-200 dark:bg-neutral-700 after:absolute after:left-[2px] after:top-[2px] after:h-5 after:w-5 after:rounded-full after:border after:border-gray-300 dark:border-neutral-600 after:bg-white dark:after:bg-neutral-300 after:transition-all after:content-[''] peer-checked:bg-primary-600 dark:peer-checked:bg-primary-500 peer-checked:after:translate-x-full peer-checked:after:border-white"></div>
              </label>
            </div>

            <div className="space-y-2 text-sm">
              <div className="flex items-center gap-2">
                <span className="font-medium text-neutral-700 dark:text-neutral-300">Trigger:</span>
                <span className="text-neutral-600 dark:text-neutral-400">{rule.trigger}</span>
              </div>
              <div className="flex items-center gap-2">
                <span className="font-medium text-neutral-700 dark:text-neutral-300">Action:</span>
                <span className="text-neutral-600 dark:text-neutral-400">{rule.action}</span>
              </div>
            </div>

            {rule.config && (
              <div className="space-y-4 pt-4 border-t border-neutral-200 dark:border-neutral-700">
                <h3 className="text-sm font-medium text-neutral-900 dark:text-neutral-100">Configuration</h3>
                {rule.config.daysDelay !== undefined && (
                  <div className="space-y-2">
                    <div className="flex items-center justify-between">
                      <label htmlFor="survey-days-delay" className="text-sm text-neutral-700 dark:text-neutral-300">Days Delay</label>
                      <span className="text-sm font-medium text-neutral-900 dark:text-neutral-100">{values.survey_days_delay} days</span>
                    </div>
                    <input id="survey-days-delay" type="range" min="1" max="30" step="1" value={values.survey_days_delay} onChange={e => setValue('survey_days_delay', parseInt(e.target.value))} className="w-full h-2 bg-neutral-200 dark:bg-neutral-700 rounded-lg appearance-none cursor-pointer accent-primary-600 dark:accent-primary-500" />
                    <div className="flex justify-between text-xs text-neutral-500 dark:text-neutral-400"><span>1 day</span><span>15 days</span><span>30 days</span></div>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      ))}

      {/* Bug fix (2026-09-19 QA audit, issue-002): this button had no onClick at
          all — clicking it was a silent no-op (no modal, no toast, no error),
          which is worse than a disclosed stub because nothing told the user the
          action did nothing. Disabled + relabeled Coming Soon, the disclosure
          pattern for unbuilt actions. */}
      <button
        disabled
        title="Creating custom workflow rules is not available yet"
        className="w-full cursor-not-allowed rounded-lg border-2 border-dashed border-neutral-300 dark:border-neutral-700 bg-white dark:bg-neutral-900 p-6 text-neutral-400 dark:text-neutral-600"
      >
        <Plus className="h-5 w-5 mx-auto mb-2" />
        <span className="text-sm font-medium">Create New Workflow Rule (Coming Soon)</span>
      </button>

      <SettingsActions onSave={save} onReset={reset} isDirty={isDirty} />

      {/* suppress unused import warning */}
      <span className="hidden"><Zap /></span>
    </div>
  );
}
