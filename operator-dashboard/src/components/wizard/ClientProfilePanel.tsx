import { useState, useEffect, useRef, memo } from 'react';
import { ZodError } from 'zod';
import { ClientBriefSchema, type ClientBrief } from '@/types/domain';
import { User, Building2, Target, Lightbulb, MessageSquare, Save, MapPin } from 'lucide-react';
import { BriefImportSection, type ParsedBriefResponse } from './BriefImportSection';
import { ImportPreviewModal } from '../ui/ImportPreviewModal';
import { ClientResearchSection } from './ClientResearchSection';
import { useQuery } from '@tanstack/react-query';
import { creditsApi } from '@/api/credits';
import { toast } from 'sonner';
import { failureMessage } from '@/utils/mutationError';
import { getFieldErrors } from '@/api/errors';
import { TONE_OPTIONS, toneLabel } from '@/config/tones';

interface Props {
  projectId?: string;
  /** The existing client being edited; client research is then saved to it. */
  clientId?: string;
  /** Wizard: hold the paid client research until the client is saved (so its result is kept). */
  researchNeedsSavedClient?: boolean;
  initialData?: Partial<ClientBrief>;
  onSave?: (brief: ClientBrief) => void | Promise<void>;
  /** Called whenever the form starts or stops differing from its initial values. */
  onDirtyChange?: (dirty: boolean) => void;
}

/** Longest company name the server accepts (clients.name is VARCHAR(255)). */
const COMPANY_NAME_MAX_LENGTH = 255;

/** On-screen order of the validated fields, used to focus the first invalid one. */
const PROFILE_FIELD_ORDER = ['companyName', 'industry', 'businessDescription', 'idealCustomer', 'mainProblemSolved'];

/** Union of string lists keeping the first spelling, comparing trimmed and case-insensitively. */
function unionIgnoringCase(...lists: string[][]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of lists.flat()) {
    const key = item.trim().toLowerCase();
    if (!key || seen.has(key)) continue;
    seen.add(key);
    out.push(item.trim());
  }
  return out;
}

// Memoized to prevent re-renders when parent updates (Performance optimization - December 25, 2025)
export const ClientProfilePanel = memo(function ClientProfilePanel({ initialData, onSave, onDirtyChange, clientId, researchNeedsSavedClient }: Props) {
  const [formData, setFormData] = useState<Partial<ClientBrief>>({
    companyName: initialData?.companyName || '',
    founderName: initialData?.founderName || '',
    industry: initialData?.industry || '',
    location: initialData?.location || '',
    businessDescription: initialData?.businessDescription || '',
    idealCustomer: initialData?.idealCustomer || '',
    mainProblemSolved: initialData?.mainProblemSolved || '',
    tonePreference: initialData?.tonePreference || 'professional',
    toneToAvoid: initialData?.toneToAvoid || '',
    brandPersonality: initialData?.brandPersonality || [],
    dataUsage: initialData?.dataUsage || 'moderate',
    platforms: initialData?.platforms || [],
    customerPainPoints: initialData?.customerPainPoints || [],
    customerQuestions: initialData?.customerQuestions || [],
    keywords: initialData?.keywords || [],
    competitors: initialData?.competitors || [],
    stories: initialData?.stories || [],
    misconceptions: initialData?.misconceptions || [],
    measurableResults: initialData?.measurableResults || '',
    postingFrequency: initialData?.postingFrequency || '',
    mainCta: initialData?.mainCta || '',
  });

  const initialSnapshot = useRef<string | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [isSubmitting, setIsSubmitting] = useState(false);
  // Set synchronously so a fast double click cannot start two saves.
  const submitting = useRef(false);

  const { data: creditData } = useQuery({
    queryKey: ['credits', 'balance'],
    queryFn: () => creditsApi.getBalance(),
  });
  const [painPoint, setPainPoint] = useState('');
  const [question, setQuestion] = useState('');
  const [answer, setAnswer] = useState('');
  const [keyword, setKeyword] = useState('');
  const [keywordError, setKeywordError] = useState<string | null>(null);
  const [competitor, setCompetitor] = useState('');
  const [personalityTrait, setPersonalityTrait] = useState('');
  const [story, setStory] = useState('');
  const [misconception, setMisconception] = useState('');

  // Brief import state
  const [showPreview, setShowPreview] = useState(false);
  const [importedData, setImportedData] = useState<ParsedBriefResponse | null>(null);

  // Update form when initialData changes (e.g., when selecting existing client).
  // This resyncs the editable form to a newly-loaded/selected client record (an
  // external data source that arrives asynchronously), so the setState is a
  // deliberate external->state sync rather than derived render state.
  useEffect(() => {
    if (initialData) {
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setFormData({
        companyName: initialData.companyName || '',
        founderName: initialData.founderName || '',
        industry: initialData.industry || '',
        location: initialData.location || '',
        businessDescription: initialData.businessDescription || '',
        idealCustomer: initialData.idealCustomer || '',
        mainProblemSolved: initialData.mainProblemSolved || '',
        tonePreference: initialData.tonePreference || 'professional',
        toneToAvoid: initialData.toneToAvoid || '',
        brandPersonality: initialData.brandPersonality || [],
        dataUsage: initialData.dataUsage || 'moderate',
        platforms: initialData.platforms || [],
        customerPainPoints: initialData.customerPainPoints || [],
        customerQuestions: initialData.customerQuestions || [],
        keywords: initialData.keywords || [],
        competitors: initialData.competitors || [],
        stories: initialData.stories || [],
        misconceptions: initialData.misconceptions || [],
        measurableResults: initialData.measurableResults || '',
        postingFrequency: initialData.postingFrequency || '',
        mainCta: initialData.mainCta || '',
      });
    }
  }, [initialData]);

  // Report dirtiness against the first-rendered values so the page can guard Cancel.
  useEffect(() => {
    const snapshot = JSON.stringify(formData);
    if (initialSnapshot.current === null) initialSnapshot.current = snapshot;
    onDirtyChange?.(snapshot !== initialSnapshot.current);
  }, [formData, onDirtyChange]);

  /** Sets one validated field and drops its (now stale) error. */
  const setField = (field: 'companyName' | 'industry' | 'businessDescription' | 'idealCustomer' | 'mainProblemSolved', value: string) => {
    setFormData({ ...formData, [field]: value });
    setErrors((prev) => {
      if (!(field in prev)) return prev;
      const rest = { ...prev };
      delete rest[field];
      return rest;
    });
  };

  const addPainPoint = () => {
    if (painPoint.trim()) {
      setFormData({
        ...formData,
        customerPainPoints: [...(formData.customerPainPoints || []), painPoint.trim()],
      });
      setPainPoint('');
    }
  };

  const removePainPoint = (index: number) => {
    setFormData({
      ...formData,
      customerPainPoints: (formData.customerPainPoints || []).filter((_, i) => i !== index),
    });
  };

  const addQuestion = () => {
    if (question.trim()) {
      // Format as "Q: question | A: answer" or just question if no answer provided
      const formattedQA = answer.trim()
        ? `Q: ${question.trim()} | A: ${answer.trim()}`
        : question.trim();

      setFormData({
        ...formData,
        customerQuestions: [...(formData.customerQuestions || []), formattedQA],
      });
      setQuestion('');
      setAnswer('');
    }
  };

  const removeQuestion = (index: number) => {
    setFormData({
      ...formData,
      customerQuestions: (formData.customerQuestions || []).filter((_, i) => i !== index),
    });
  };

  const addKeyword = () => {
    const next = keyword.trim();
    if (!next) return;
    const existing = formData.keywords || [];
    if (existing.some((k) => k.toLowerCase() === next.toLowerCase())) {
      setKeywordError(`"${next}" is already added`);
      return;
    }
    setKeywordError(null);
    setFormData({ ...formData, keywords: [...existing, next] });
    setKeyword('');
  };

  const removeKeyword = (index: number) => {
    setFormData({
      ...formData,
      keywords: (formData.keywords || []).filter((_, i) => i !== index),
    });
  };

  const addCompetitor = () => {
    if (competitor.trim() && (formData.competitors || []).length < 5) {
      setFormData({
        ...formData,
        competitors: [...(formData.competitors || []), competitor.trim()],
      });
      setCompetitor('');
    }
  };

  const removeCompetitor = (index: number) => {
    setFormData({
      ...formData,
      competitors: (formData.competitors || []).filter((_, i) => i !== index),
    });
  };


  const addPersonalityTrait = () => {
    if (personalityTrait.trim()) {
      setFormData({ ...formData, brandPersonality: [...(formData.brandPersonality || []), personalityTrait.trim()] });
      setPersonalityTrait('');
    }
  };

  const removePersonalityTrait = (index: number) => {
    setFormData({ ...formData, brandPersonality: (formData.brandPersonality || []).filter((_, i) => i !== index) });
  };

  const addStory = () => {
    if (story.trim()) {
      setFormData({ ...formData, stories: [...(formData.stories || []), story.trim()] });
      setStory('');
    }
  };

  const removeStory = (index: number) => {
    setFormData({ ...formData, stories: (formData.stories || []).filter((_, i) => i !== index) });
  };

  const addMisconception = () => {
    if (misconception.trim()) {
      setFormData({ ...formData, misconceptions: [...(formData.misconceptions || []), misconception.trim()] });
      setMisconception('');
    }
  };

  const removeMisconception = (index: number) => {
    setFormData({ ...formData, misconceptions: (formData.misconceptions || []).filter((_, i) => i !== index) });
  };

  // Brief import handlers
  const handleBriefImport = (parsed: ParsedBriefResponse) => {
    setImportedData(parsed);
    setShowPreview(true);
  };

  const handleConfirmImport = () => {
    if (!importedData) return;

    // Merge imported data with current form data
    const merged: Partial<ClientBrief> = { ...formData };

    // String fields: Use imported if current is empty
    const stringFields: (keyof ClientBrief)[] = [
      'companyName',
      'founderName',
      'industry',
      'location',
      'businessDescription',
      'idealCustomer',
      'mainProblemSolved',
      'tonePreference',
      'toneToAvoid',
      'dataUsage',
      'measurableResults',
      'postingFrequency',
      'mainCta',
    ];

    stringFields.forEach((field) => {
      let importedValue = importedData.fields[field]?.value;
      if (importedValue) {
        // Handle tonePreference being returned as array - take first element
        if (field === 'tonePreference' && Array.isArray(importedValue)) {
          importedValue = importedValue[0];
        }
        (merged as Record<string, unknown>)[field as string] = importedValue;
      }
    });

    // Array fields: Union without duplicates
    const arrayFields: (keyof ClientBrief)[] = [
      'platforms',
      'customerPainPoints',
      'customerQuestions',
      'keywords',
      'competitors',
      'brandPersonality',
      'stories',
      'misconceptions',
      'keyPhrases',
    ];

    arrayFields.forEach((field) => {
      const currentArray: string[] = Array.isArray(merged[field]) ? (merged[field] as string[]) : [];
      const importedArray: string[] = Array.isArray(importedData.fields[field]?.value)
        ? (importedData.fields[field]!.value as string[])
        : [];
      (merged as Record<string, unknown>)[field as string] =
        field === 'keywords' ? unionIgnoringCase(currentArray, importedArray) : [...new Set([...currentArray, ...importedArray])];
    });

    setFormData(merged);
    setShowPreview(false);
    setImportedData(null);
  };

  const handleResearchApply = (researched: Partial<ClientBrief>) => {
    const next: Partial<ClientBrief> = { ...formData };
    // String fields: apply if current is empty
    const stringKeys = [
      'founderName', 'industry', 'businessDescription', 'idealCustomer',
      'mainProblemSolved', 'tonePreference', 'toneToAvoid', 'measurableResults',
      'postingFrequency', 'mainCta',
    ] as const;
    for (const k of stringKeys) {
      const v = researched[k] as string | undefined;
      if (v && !next[k]) {
        (next as Record<string, unknown>)[k] = v;
      }
    }
    // Array fields: union without duplicates
    const arrayKeys = [
      'customerPainPoints', 'customerQuestions', 'keywords', 'competitors',
      'brandPersonality', 'keyPhrases', 'platforms', 'stories', 'misconceptions',
    ] as const;
    for (const k of arrayKeys) {
      const existing = (next[k] as string[] | undefined) ?? [];
      const incoming = (researched[k] as string[] | undefined) ?? [];
      (next as Record<string, unknown>)[k] =
        k === 'keywords' ? unionIgnoringCase(existing, incoming) : [...new Set([...existing, ...incoming])];
    }
    setFormData(next);
  };

  /**
   * ARIA wiring for a validated field: a stable id (so the first invalid field can be
   * focused), `aria-invalid`, and `aria-describedby` pointing at its inline message.
   */
  const fieldA11y = (field: string) => ({
    id: `profile-${field}`,
    'aria-invalid': errors[field] ? (true as const) : undefined,
    'aria-describedby': errors[field] ? `profile-${field}-error` : undefined,
  });

  const handleSubmit = async () => {
    try {
      // Use lenient schema for profile saves - strict minimums are for research tools (backend enforces)
      const ProfileSaveSchema = ClientBriefSchema.extend({
        businessDescription: ClientBriefSchema.shape.businessDescription.min(1, 'Business description is required'),
        idealCustomer: ClientBriefSchema.shape.idealCustomer.min(1, 'Target audience is required'),
      });
      const validated = ProfileSaveSchema.parse(formData);
      setErrors({});
      if (submitting.current) return;
      submitting.current = true;
      setIsSubmitting(true);

      // onSave might be async, so await it
      await onSave?.(validated);

      submitting.current = false;
      setIsSubmitting(false);
    } catch (error: unknown) {
      submitting.current = false;
      setIsSubmitting(false);

      // Handle validation errors. Zod 4 reports them on `.issues` (it has no `.errors`,
      // so before Bug #301 a validation failure fell through to the API-error alert).
      const issues: unknown[] | null =
        error instanceof ZodError
          ? error.issues
          : error && typeof error === 'object' && 'errors' in error && Array.isArray(error.errors)
            ? error.errors
            : null;
      if (issues) {
        const fieldErrors: Record<string, string> = {};
        issues.forEach((err: unknown) => {
          if (err && typeof err === 'object' && 'path' in err && Array.isArray(err.path) && 'message' in err) {
            const field = String(err.path[0]);
            const message = typeof err.message === 'string' ? err.message : 'Invalid value';
            fieldErrors[field] = message;
          }
        });
        setErrors(fieldErrors);
        // Focus the first invalid field in on-screen order (the Save button is far below it).
        const first = PROFILE_FIELD_ORDER.find((f) => fieldErrors[f]) ?? Object.keys(fieldErrors)[0];
        if (first) document.getElementById(`profile-${first}`)?.focus();
      } else if (Object.keys(getFieldErrors(error)).length > 0) {
        // Server-side validation (422): show it against the field, like client-side errors.
        const fieldErrors = getFieldErrors(error);
        // The API calls the company name `name`; the form calls it `companyName`.
        if ('name' in fieldErrors) {
          fieldErrors.companyName = fieldErrors.name;
          delete fieldErrors.name;
        }
        setErrors(fieldErrors);
        const first = PROFILE_FIELD_ORDER.find((f) => fieldErrors[f]) ?? Object.keys(fieldErrors)[0];
        if (first) document.getElementById(`profile-${first}`)?.focus();
      } else {
        // Handle other errors (e.g., API errors)
        // Say why (FastAPI detail, or "try again in N minutes" on a 429 - Bug #301).
        console.error('Error saving profile:', error);
        toast.error(failureMessage("Couldn't save the profile", error));
      }
    }
  };

  return (
    <div className="rounded-lg border border-slate-200 dark:border-slate-700 bg-white dark:bg-neutral-800 p-6 shadow-sm">
      <div className="mb-4 flex items-center gap-2">
        <Building2 className="h-5 w-5 text-blue-600 dark:text-blue-400" />
        <h2 className="text-lg font-semibold text-slate-900 dark:text-neutral-100">Client Profile</h2>
      </div>
      <p className="mb-6 text-sm text-slate-600 dark:text-neutral-400">
        Gather essential information about the client, their business, and their target audience.
      </p>

      {/* Brief Import Section */}
      <BriefImportSection onImport={handleBriefImport} />

      {/* Client Research Section */}
      <ClientResearchSection
        businessName={(formData.companyName as string) ?? ''}
        location={(formData.location as string) ?? ''}
        creditBalance={creditData?.balance}
        clientId={clientId}
        requireSavedClient={researchNeedsSavedClient}
        onApply={handleResearchApply}
      />

      <div className="space-y-6">
        {/* Company Name */}
        <div>
          <label htmlFor="profile-companyName" className="mb-1 flex items-center gap-2 text-sm font-medium text-slate-800 dark:text-neutral-200">
            <User className="h-4 w-4 text-slate-600 dark:text-neutral-400" />
            Company / Business Name
          </label>
          <input
            {...fieldA11y('companyName')}
            type="text"
            value={formData.companyName}
            onChange={(e) => setField('companyName', e.target.value)}
            placeholder="Acme Corp"
            maxLength={COMPANY_NAME_MAX_LENGTH}
            className={`w-full rounded-md border px-3 py-2 text-sm bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500 ${
              errors.companyName ? 'border-rose-500 dark:border-rose-400' : 'border-slate-200 dark:border-slate-700'
            }`}
          />
          {errors.companyName && <p id={`profile-companyName-error`} className="mt-1 text-xs text-rose-600 dark:text-rose-400">{errors.companyName}</p>}
        </div>

        {/* Founder Name */}
        <div>
          <label htmlFor="profile-founderName" className="mb-1 flex items-center gap-2 text-sm font-medium text-slate-800 dark:text-neutral-200">
            <User className="h-4 w-4 text-slate-600 dark:text-neutral-400" />
            Founder / Primary Voice Name
          </label>
          <input id="profile-founderName"
            type="text"
            value={formData.founderName ?? ''}
            onChange={(e) => setFormData({ ...formData, founderName: e.target.value })}
            placeholder="e.g., Dr. Sarah Kim, John Smith"
            className="w-full rounded-md border border-slate-200 dark:border-slate-700 px-3 py-2 text-sm bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500"
          />
          <p className="mt-1 text-xs text-slate-500 dark:text-neutral-400">
            Used in personal brand content templates.
          </p>
        </div>

        {/* Industry */}
        <div>
          <label htmlFor="profile-industry" className="mb-1 flex items-center gap-2 text-sm font-medium text-slate-800 dark:text-neutral-200">
            <Building2 className="h-4 w-4 text-slate-600 dark:text-neutral-400" />
            Industry
          </label>
          <input
            {...fieldA11y('industry')}
            type="text"
            value={formData.industry}
            onChange={(e) => setField('industry', e.target.value)}
            placeholder="e.g., dental practice, medical equipment manufacturer, project management software"
            className={`w-full rounded-md border px-3 py-2 text-sm bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500 ${
              errors.industry ? 'border-rose-500 dark:border-rose-400' : 'border-slate-200 dark:border-slate-700'
            }`}
          />
          {errors.industry && <p id={`profile-industry-error`} className="mt-1 text-xs text-rose-600 dark:text-rose-400">{errors.industry}</p>}
          <p className="mt-1 text-xs text-slate-500 dark:text-neutral-400">
            Be specific (defines direct competitors). Use "dental practice" not "healthcare", "accounting firm" not "finance". Auto-inferred if not provided.
          </p>
        </div>

        {/* Location */}
        <div>
          <label htmlFor="profile-location" className="mb-1 flex items-center gap-2 text-sm font-medium text-slate-800 dark:text-neutral-200">
            <MapPin className="h-4 w-4 text-slate-600 dark:text-neutral-400" />
            Location
          </label>
          <input id="profile-location"
            type="text"
            value={formData.location}
            onChange={(e) => setFormData({ ...formData, location: e.target.value })}
            placeholder="e.g., San Francisco, California, USA, Remote, Global"
            className="w-full rounded-md border border-slate-200 dark:border-slate-700 px-3 py-2 text-sm bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500"
          />
          <p className="mt-1 text-xs text-slate-500 dark:text-neutral-400">
            Geographic area or regions served. Helps with location-aware content and market context.
          </p>
        </div>

        {/* Business Description */}
        <div>
          <label htmlFor="profile-businessDescription" className="mb-1 flex items-center justify-between text-sm font-medium text-slate-800 dark:text-neutral-200">
            <span className="flex items-center gap-2">
              <Building2 className="h-4 w-4 text-slate-600 dark:text-neutral-400" />
              Business Description <span className="text-rose-500">*</span>
            </span>
            <span
              className={`text-xs ${
                (formData.businessDescription || '').length >= 70
                  ? 'text-emerald-600 dark:text-emerald-400'
                  : 'text-slate-500 dark:text-neutral-400'
              }`}
            >
              {(formData.businessDescription || '').length}/70 characters
            </span>
          </label>
          <textarea
            {...fieldA11y('businessDescription')}
            value={formData.businessDescription}
            onChange={(e) => setField('businessDescription', e.target.value)}
            placeholder="We provide cloud-based project management software for small teams..."
            rows={4}
            className={`w-full rounded-md border px-3 py-2 text-sm bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500 ${
              errors.businessDescription ? 'border-rose-500 dark:border-rose-400' : 'border-slate-200 dark:border-slate-700'
            }`}
          />
          {errors.businessDescription && (
            <p id={`profile-businessDescription-error`} className="mt-1 text-xs text-rose-600 dark:text-rose-400">{errors.businessDescription}</p>
          )}
          <p className="mt-1 text-xs text-slate-500 dark:text-neutral-400">
            Required for research tools. Describe what your business does and what makes it unique.
          </p>
        </div>

        {/* Ideal Customer */}
        <div>
          <label htmlFor="profile-idealCustomer" className="mb-1 flex items-center justify-between text-sm font-medium text-slate-800 dark:text-neutral-200">
            <span className="flex items-center gap-2">
              <Target className="h-4 w-4 text-slate-600 dark:text-neutral-400" />
              Target Audience <span className="text-rose-500">*</span>
            </span>
            <span
              className={`text-xs ${
                (formData.idealCustomer || '').length >= 20
                  ? 'text-emerald-600 dark:text-emerald-400'
                  : 'text-slate-500 dark:text-neutral-400'
              }`}
            >
              {(formData.idealCustomer || '').length}/20 characters
            </span>
          </label>
          <textarea
            {...fieldA11y('idealCustomer')}
            value={formData.idealCustomer}
            onChange={(e) => setField('idealCustomer', e.target.value)}
            placeholder="Small business owners with 5-20 employees who struggle with team coordination..."
            rows={3}
            className={`w-full rounded-md border px-3 py-2 text-sm bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500 ${
              errors.idealCustomer ? 'border-rose-500 dark:border-rose-400' : 'border-slate-200 dark:border-slate-700'
            }`}
          />
          {errors.idealCustomer && <p id={`profile-idealCustomer-error`} className="mt-1 text-xs text-rose-600 dark:text-rose-400">{errors.idealCustomer}</p>}
          <p className="mt-1 text-xs text-slate-500 dark:text-neutral-400">
            Required for research tools. Who is your ideal customer or target audience?
          </p>
        </div>

        {/* Main Problem Solved */}
        <div>
          <label htmlFor="profile-mainProblemSolved" className="mb-1 flex items-center justify-between text-sm font-medium text-slate-800 dark:text-neutral-200">
            <span className="flex items-center gap-2">
              <Lightbulb className="h-4 w-4 text-slate-600 dark:text-neutral-400" />
              Main Problem Solved
            </span>
            <span
              className={`text-xs ${
                (formData.mainProblemSolved || '').length >= 30
                  ? 'text-emerald-600 dark:text-emerald-400'
                  : 'text-slate-500 dark:text-neutral-400'
              }`}
            >
              {(formData.mainProblemSolved || '').length}/30 characters
            </span>
          </label>
          <textarea
            {...fieldA11y('mainProblemSolved')}
            value={formData.mainProblemSolved}
            onChange={(e) => setField('mainProblemSolved', e.target.value)}
            placeholder="We eliminate the chaos of scattered communication and missed deadlines..."
            rows={3}
            className={`w-full rounded-md border px-3 py-2 text-sm bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500 ${
              errors.mainProblemSolved ? 'border-rose-500 dark:border-rose-400' : 'border-slate-200 dark:border-slate-700'
            }`}
          />
          {errors.mainProblemSolved && (
            <p id={`profile-mainProblemSolved-error`} className="mt-1 text-xs text-rose-600 dark:text-rose-400">{errors.mainProblemSolved}</p>
          )}
        </div>

        {/* Tone Preference */}
        <div>
          <label htmlFor="profile-tonePreference" className="mb-1 flex items-center gap-2 text-sm font-medium text-slate-800 dark:text-neutral-200">
            <MessageSquare className="h-4 w-4 text-slate-600 dark:text-neutral-400" />
            Tone Preference
          </label>
          <select id="profile-tonePreference"
            value={formData.tonePreference}
            onChange={(e) => setFormData({ ...formData, tonePreference: e.target.value })}
            className="w-full rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 px-3 py-2 text-sm"
          >
            {TONE_OPTIONS.map((tone) => (
              <option key={tone} value={tone}>
                {toneLabel(tone)}
              </option>
            ))}
          </select>
        </div>

        {/* Tone to Avoid */}
        <div>
          <label htmlFor="profile-toneToAvoid" className="mb-1 flex items-center gap-2 text-sm font-medium text-slate-800 dark:text-neutral-200">
            <MessageSquare className="h-4 w-4 text-slate-600 dark:text-neutral-400" />
            Tone to Avoid
          </label>
          <input id="profile-toneToAvoid"
            type="text"
            value={formData.toneToAvoid ?? ''}
            onChange={(e) => setFormData({ ...formData, toneToAvoid: e.target.value })}
            placeholder="e.g., salesy, corporate jargon, overly casual"
            className="w-full rounded-md border border-slate-200 dark:border-slate-700 px-3 py-2 text-sm bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500"
          />
        </div>

        {/* Brand Personality */}
        <div>
          <label htmlFor="profile-personalityTrait" className="mb-2 block text-sm font-medium text-slate-800 dark:text-neutral-200">Brand Personality Traits</label>
          <div className="flex gap-2">
            <input id="profile-personalityTrait"
              type="text"
              value={personalityTrait}
              onChange={(e) => setPersonalityTrait(e.target.value)}
              onKeyPress={(e) => e.key === 'Enter' && (e.preventDefault(), addPersonalityTrait())}
              placeholder="e.g., Direct, Witty, Warm, Data-driven"
              className="flex-1 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500 px-3 py-2 text-sm"
            />
            <button type="button" onClick={addPersonalityTrait} className="rounded-md bg-slate-100 dark:bg-slate-700 px-3 py-2 text-sm font-medium text-slate-700 dark:text-neutral-200 hover:bg-slate-200 dark:hover:bg-slate-600">Add</button>
          </div>
          {(formData.brandPersonality || []).length > 0 && (
            <ul className="mt-2 flex flex-wrap gap-1">
              {formData.brandPersonality?.map((trait, i) => (
                <li key={i} className="inline-flex items-center gap-1 rounded-full bg-orange-50 dark:bg-orange-900/20 px-3 py-1 text-sm text-orange-800 dark:text-orange-300">
                  <span>{trait}</span>
                  <button onClick={() => removePersonalityTrait(i)} className="text-orange-600 dark:text-orange-400 hover:text-orange-800 font-bold">×</button>
                </li>
              ))}
            </ul>
          )}
          <p className="mt-1 text-xs text-slate-500 dark:text-neutral-400">Choose 2–4 traits. Controls content voice and style.</p>
        </div>

        {/* Data Usage */}
        <div>
          <label htmlFor="profile-dataUsage" className="mb-1 flex items-center gap-2 text-sm font-medium text-slate-800 dark:text-neutral-200">
            <Lightbulb className="h-4 w-4 text-slate-600 dark:text-neutral-400" />
            Data & Statistics Usage
          </label>
          <select id="profile-dataUsage"
            value={formData.dataUsage ?? 'moderate'}
            onChange={(e) => setFormData({ ...formData, dataUsage: e.target.value })}
            className="w-full rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 px-3 py-2 text-sm"
          >
            <option value="heavy">Heavy — loves numbers and stats</option>
            <option value="moderate">Moderate — mix of story and data</option>
            <option value="minimal">Minimal — personal/anecdotal preferred</option>
          </select>
        </div>

        {/* Posting Frequency */}
        <div>
          <label htmlFor="profile-postingFrequency" className="mb-1 flex items-center gap-2 text-sm font-medium text-slate-800 dark:text-neutral-200">
            <MessageSquare className="h-4 w-4 text-slate-600 dark:text-neutral-400" />
            Desired Posting Frequency
          </label>
          <input id="profile-postingFrequency"
            type="text"
            value={formData.postingFrequency ?? ''}
            onChange={(e) => setFormData({ ...formData, postingFrequency: e.target.value })}
            placeholder="e.g., 3-4x weekly, daily, 2x per week"
            className="w-full rounded-md border border-slate-200 dark:border-slate-700 px-3 py-2 text-sm bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500"
          />
        </div>

        {/* Main CTA */}
        <div>
          <label htmlFor="profile-mainCta" className="mb-1 flex items-center gap-2 text-sm font-medium text-slate-800 dark:text-neutral-200">
            <Target className="h-4 w-4 text-slate-600 dark:text-neutral-400" />
            Primary Call to Action
          </label>
          <input id="profile-mainCta"
            type="text"
            value={formData.mainCta ?? ''}
            onChange={(e) => setFormData({ ...formData, mainCta: e.target.value })}
            placeholder="e.g., Book a free consultation, Download the guide"
            className="w-full rounded-md border border-slate-200 dark:border-slate-700 px-3 py-2 text-sm bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500"
          />
          <p className="mt-1 text-xs text-slate-500 dark:text-neutral-400">
            Appended to every post. Use a statement, not a question.
          </p>
        </div>

        {/* Measurable Results */}
        <div>
          <label htmlFor="profile-measurableResults" className="mb-1 flex items-center gap-2 text-sm font-medium text-slate-800 dark:text-neutral-200">
            <Lightbulb className="h-4 w-4 text-slate-600 dark:text-neutral-400" />
            Measurable Results / Proof Points
          </label>
          <textarea id="profile-measurableResults"
            value={formData.measurableResults ?? ''}
            onChange={(e) => setFormData({ ...formData, measurableResults: e.target.value })}
            placeholder="e.g., 90% of clients report lower anxiety, 47% of new clients are referrals, reduced sales cycle from 90 to 45 days"
            rows={3}
            className="w-full rounded-md border border-slate-200 dark:border-slate-700 px-3 py-2 text-sm bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500"
          />
          <p className="mt-1 text-xs text-slate-500 dark:text-neutral-400">
            Stats, percentages, and outcomes used in content to build credibility.
          </p>
        </div>

        {/* Customer Pain Points */}
        <div>
          <label htmlFor="profile-painPoint" className="mb-2 block text-sm font-medium text-slate-800 dark:text-neutral-200">Customer Pain Points</label>
          <div className="flex gap-2">
            <input id="profile-painPoint"
              type="text"
              value={painPoint}
              onChange={(e) => setPainPoint(e.target.value)}
              onKeyPress={(e) => e.key === 'Enter' && (e.preventDefault(), addPainPoint())}
              placeholder="Add a pain point..."
              className="flex-1 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500 px-3 py-2 text-sm"
            />
            <button
              type="button"
              onClick={addPainPoint}
              className="rounded-md bg-slate-100 dark:bg-slate-700 px-3 py-2 text-sm font-medium text-slate-700 dark:text-neutral-200 hover:bg-slate-200 dark:hover:bg-slate-600"
            >
              Add
            </button>
          </div>
          {(formData.customerPainPoints || []).length > 0 && (
            <ul className="mt-2 space-y-1">
              {formData.customerPainPoints?.map((point, i) => (
                <li key={i} className="flex items-center justify-between rounded-md bg-slate-50 dark:bg-neutral-800 px-3 py-2 text-sm text-slate-900 dark:text-neutral-100">
                  <span>{point}</span>
                  <button onClick={() => removePainPoint(i)} className="text-rose-600 dark:text-rose-400 hover:text-rose-800 dark:hover:text-rose-300">
                    ×
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>

        {/* SEO Keywords */}
        <div>
          <label htmlFor="profile-keyword" className="mb-2 flex items-center justify-between text-sm font-medium text-slate-800 dark:text-neutral-200">
            <span>SEO Keywords</span>
            <span className={`text-xs ${(formData.keywords || []).length >= 5 ? 'text-emerald-600 dark:text-emerald-400' : 'text-slate-500 dark:text-neutral-400'}`}>
              {(formData.keywords || []).length}/5 keywords {(formData.keywords || []).length >= 5 && '✓'}
            </span>
          </label>
          <div className="flex gap-2">
            <input id="profile-keyword"
              type="text"
              value={keyword}
              onChange={(e) => {
                setKeyword(e.target.value);
                setKeywordError(null);
              }}
              onKeyPress={(e) => e.key === 'Enter' && (e.preventDefault(), addKeyword())}
              placeholder="Add a keyword (e.g., project management)"
              className="flex-1 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500 px-3 py-2 text-sm"
            />
            <button
              type="button"
              onClick={addKeyword}
              className="rounded-md bg-slate-100 dark:bg-slate-700 px-3 py-2 text-sm font-medium text-slate-700 dark:text-neutral-200 hover:bg-slate-200 dark:hover:bg-slate-600"
            >
              Add
            </button>
          </div>
          {keywordError && (
            <p role="alert" className="mt-1 text-xs text-rose-600 dark:text-rose-400">{keywordError}</p>
          )}
          {(formData.keywords || []).length > 0 && (
            <ul className="mt-2 flex flex-wrap gap-1">
              {formData.keywords?.map((kw, i) => (
                <li key={i} className="inline-flex items-center gap-1 rounded-full bg-blue-50 dark:bg-blue-900/20 px-3 py-1 text-sm text-blue-800 dark:text-blue-300">
                  <span>{kw}</span>
                  <button onClick={() => removeKeyword(i)} className="text-blue-600 dark:text-blue-400 hover:text-blue-800 dark:hover:text-blue-300 font-bold">
                    ×
                  </button>
                </li>
              ))}
            </ul>
          )}
          <p className="mt-2 text-xs text-slate-500 dark:text-neutral-400">
            {(formData.keywords || []).length >= 5
              ? '✓ You have 5+ keywords. SEO research tool is optional for this client.'
              : 'Add 5+ keywords to skip the SEO research tool, or use the SEO research tool to generate keywords automatically.'}
          </p>
        </div>

        {/* Competitors */}
        <div>
          <label htmlFor="profile-competitor" className="mb-2 flex items-center justify-between text-sm font-medium text-slate-800 dark:text-neutral-200">
            <span>Competitors</span>
            <span className={`text-xs ${(formData.competitors || []).length >= 1 ? 'text-emerald-600 dark:text-emerald-400' : 'text-slate-500 dark:text-neutral-400'}`}>
              {(formData.competitors || []).length}/5 competitors {(formData.competitors || []).length >= 1 && '✓'}
            </span>
          </label>
          <div className="flex gap-2">
            <input id="profile-competitor"
              type="text"
              value={competitor}
              onChange={(e) => setCompetitor(e.target.value)}
              onKeyPress={(e) => e.key === 'Enter' && (e.preventDefault(), addCompetitor())}
              placeholder="Add a competitor (e.g., HubSpot)"
              className="flex-1 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500 px-3 py-2 text-sm"
              disabled={(formData.competitors || []).length >= 5}
            />
            <button
              type="button"
              onClick={addCompetitor}
              disabled={(formData.competitors || []).length >= 5}
              className="rounded-md bg-slate-100 dark:bg-slate-700 px-3 py-2 text-sm font-medium text-slate-700 dark:text-neutral-200 hover:bg-slate-200 dark:hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed"
            >
              Add
            </button>
          </div>
          {(formData.competitors || []).length > 0 && (
            <ul className="mt-2 flex flex-wrap gap-1">
              {formData.competitors?.map((comp, i) => (
                <li key={i} className="inline-flex items-center gap-1 rounded-full bg-purple-50 dark:bg-purple-900/20 px-3 py-1 text-sm text-purple-800 dark:text-purple-300">
                  <span>{comp}</span>
                  <button onClick={() => removeCompetitor(i)} className="text-purple-600 dark:text-purple-400 hover:text-purple-800 dark:hover:text-purple-300 font-bold">
                    ×
                  </button>
                </li>
              ))}
            </ul>
          )}
          <p className="mt-2 text-xs text-slate-500 dark:text-neutral-400">
            {(formData.competitors || []).length >= 1
              ? '✓ Competitive Analysis tool will auto-populate with these competitors.'
              : 'Add 1-5 competitors to auto-populate the Competitive Analysis research tool.'}
          </p>
        </div>

        {/* Customer Questions */}
        <div>
          <label htmlFor="profile-question" className="mb-2 block text-sm font-medium text-slate-800 dark:text-neutral-200">Common Customer Questions & Answers</label>
          <div className="space-y-2">
            <input id="profile-question"
              type="text"
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
              placeholder="Question: What do customers ask?"
              className="w-full rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500 px-3 py-2 text-sm"
            />
            <div className="flex gap-2">
              <textarea
                aria-label="Answer to the customer question"
                value={answer}
                onChange={(e) => setAnswer(e.target.value)}
                placeholder="Answer: Your response to this question..."
                rows={2}
                className="flex-1 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500 px-3 py-2 text-sm"
              />
              <button
                type="button"
                onClick={addQuestion}
                disabled={!question.trim()}
                className="rounded-md bg-slate-100 dark:bg-slate-700 px-3 py-2 text-sm font-medium text-slate-700 dark:text-neutral-200 hover:bg-slate-200 dark:hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed self-start"
              >
                Add
              </button>
            </div>
          </div>
          {(formData.customerQuestions || []).length > 0 && (
            <ul className="mt-2 space-y-2">
              {formData.customerQuestions?.map((q, i) => {
                // Parse Q&A format if present
                const hasFormat = q.includes('Q:') && q.includes('A:');
                const parts = hasFormat ? q.split('|').map(p => p.trim()) : [q];
                const questionPart = parts[0]?.replace('Q:', '').trim() || q;
                const answerPart = parts[1]?.replace('A:', '').trim();

                return (
                  <li key={i} className="rounded-md bg-slate-50 dark:bg-neutral-800 px-3 py-2 text-sm">
                    <div className="flex items-start justify-between gap-2">
                      <div className="flex-1 space-y-1">
                        <div className="font-medium text-slate-900 dark:text-neutral-100">
                          <span className="text-blue-600 dark:text-blue-400">Q:</span> {questionPart}
                        </div>
                        {answerPart && (
                          <div className="text-slate-700 dark:text-neutral-300 pl-4">
                            <span className="text-green-600 dark:text-green-400">A:</span> {answerPart}
                          </div>
                        )}
                      </div>
                      <button onClick={() => removeQuestion(i)} className="text-rose-600 dark:text-rose-400 hover:text-rose-800 dark:hover:text-rose-300 flex-shrink-0">
                        ×
                      </button>
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </div>

        {/* Stories */}
        <div>
          <label htmlFor="profile-story" className="mb-2 block text-sm font-medium text-slate-800 dark:text-neutral-200">Stories / Founder Journey / Customer Wins</label>
          <div className="flex gap-2">
            <input id="profile-story"
              type="text"
              value={story}
              onChange={(e) => setStory(e.target.value)}
              onKeyPress={(e) => e.key === 'Enter' && (e.preventDefault(), addStory())}
              placeholder="e.g., Helped a client cut their sales cycle in half"
              className="flex-1 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500 px-3 py-2 text-sm"
            />
            <button type="button" onClick={addStory} className="rounded-md bg-slate-100 dark:bg-slate-700 px-3 py-2 text-sm font-medium text-slate-700 dark:text-neutral-200 hover:bg-slate-200 dark:hover:bg-slate-600">Add</button>
          </div>
          {(formData.stories || []).length > 0 && (
            <ul className="mt-2 space-y-1">
              {formData.stories?.map((s, i) => (
                <li key={i} className="flex items-center justify-between rounded-md bg-slate-50 dark:bg-neutral-800 px-3 py-2 text-sm text-slate-900 dark:text-neutral-100">
                  <span>{s}</span>
                  <button onClick={() => removeStory(i)} className="text-rose-600 dark:text-rose-400 hover:text-rose-800 dark:hover:text-rose-300">×</button>
                </li>
              ))}
            </ul>
          )}
          <p className="mt-1 text-xs text-slate-500 dark:text-neutral-400">Used in personal story and case study templates.</p>
        </div>

        {/* Misconceptions / Topics to Avoid */}
        <div>
          <label htmlFor="profile-misconception" className="mb-2 block text-sm font-medium text-slate-800 dark:text-neutral-200">Industry Misconceptions / Topics to Avoid</label>
          <div className="flex gap-2">
            <input id="profile-misconception"
              type="text"
              value={misconception}
              onChange={(e) => setMisconception(e.target.value)}
              onKeyPress={(e) => e.key === 'Enter' && (e.preventDefault(), addMisconception())}
              placeholder="e.g., 'You need 10k followers to get clients'"
              className="flex-1 rounded-md border border-slate-200 dark:border-slate-700 bg-white dark:bg-neutral-900 text-slate-900 dark:text-neutral-100 placeholder:text-slate-400 dark:placeholder:text-neutral-500 px-3 py-2 text-sm"
            />
            <button type="button" onClick={addMisconception} className="rounded-md bg-slate-100 dark:bg-slate-700 px-3 py-2 text-sm font-medium text-slate-700 dark:text-neutral-200 hover:bg-slate-200 dark:hover:bg-slate-600">Add</button>
          </div>
          {(formData.misconceptions || []).length > 0 && (
            <ul className="mt-2 space-y-1">
              {formData.misconceptions?.map((m, i) => (
                <li key={i} className="flex items-center justify-between rounded-md bg-slate-50 dark:bg-neutral-800 px-3 py-2 text-sm text-slate-900 dark:text-neutral-100">
                  <span>{m}</span>
                  <button onClick={() => removeMisconception(i)} className="text-rose-600 dark:text-rose-400 hover:text-rose-800 dark:hover:text-rose-300">×</button>
                </li>
              ))}
            </ul>
          )}
          <p className="mt-1 text-xs text-slate-500 dark:text-neutral-400">Myths or claims to debunk in content. Also used to avoid sensitive topics.</p>
        </div>

        {/* Save Button */}
        {Object.keys(errors).length > 0 && (
          <div
            role="alert"
            className="rounded-md border border-rose-300 bg-rose-50 p-3 text-sm text-rose-800 dark:border-rose-700 dark:bg-rose-950 dark:text-rose-200"
          >
            <p className="font-medium">
              The profile wasn't saved. Fix {Object.keys(errors).length === 1 ? 'this field' : 'these fields'}:
            </p>
            <ul className="mt-1 list-disc pl-5">
              {Object.entries(errors).map(([field, message]) => (
                <li key={field}>
                  <a
                    href={`#profile-${field}`}
                    className="underline"
                    onClick={(e) => {
                      e.preventDefault();
                      document.getElementById(`profile-${field}`)?.focus();
                    }}
                  >
                    {message}
                  </a>
                </li>
              ))}
            </ul>
          </div>
        )}
        <div className="flex justify-end border-t border-slate-200 dark:border-slate-700 pt-4">
          <button
            onClick={handleSubmit}
            disabled={isSubmitting}
            className="inline-flex items-center gap-2 rounded-md bg-blue-600 dark:bg-blue-500 px-4 py-2 text-sm font-semibold text-white shadow-sm hover:bg-blue-700 dark:hover:bg-blue-600 disabled:opacity-50 disabled:cursor-not-allowed"
          >
            <Save className="h-4 w-4" />
            {isSubmitting ? 'Saving...' : 'Save Profile'}
          </button>
        </div>
      </div>

      {/* Import Preview Modal */}
      {importedData && (
        <ImportPreviewModal
          open={showPreview}
          onClose={() => setShowPreview(false)}
          onConfirm={handleConfirmImport}
          currentData={formData}
          importedData={importedData}
        />
      )}
    </div>
  );
});
