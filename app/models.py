from datetime import date
from typing import Literal
from pydantic import BaseModel, Field, ConfigDict, model_validator, field_validator


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class Profile(Model):
    name: str = Field(default='', max_length=100)
    headline: str = Field(default='', max_length=180)
    skills: list[str] = Field(default_factory=list, max_length=60)
    experience_years: float | None = Field(default=None, ge=0, le=60)
    experience_evidence: str = Field(default='', max_length=600)
    summary: str = Field(default='', max_length=1200)


class Filters(Model):
    roles: list[str] = Field(default_factory=lambda: ['AI Engineer'], max_length=12)
    locations: list[str] = Field(default_factory=list, max_length=12)
    workplace: Literal['any', 'remote', 'hybrid', 'onsite'] = 'any'
    date_mode: Literal['days', 'range'] = 'days'
    lookback_days: int = Field(default=7, ge=1, le=365)
    date_from: date | None = None
    date_to: date | None = None
    timezone_offset: int = Field(default=0, ge=-840, le=840)
    experience_min: float = Field(default=0, ge=0, le=60)
    experience_max: float = Field(default=6, ge=0, le=60)
    compatible_only: bool = False
    resume_match: bool = False
    include_related: bool = True
    include_unknown_date: bool = False
    include_unknown_experience: bool = True
    required_skills: list[str] = Field(default_factory=list, max_length=20)
    preferred_skills: list[str] = Field(default_factory=list, max_length=30)
    excluded_companies: list[str] = Field(default_factory=list, max_length=30)
    companies: list[str] = Field(default_factory=list, max_length=30)
    source_scope: Literal['all','selected'] = 'all'
    discover_companies: bool = True
    sources: list[str] = Field(default_factory=lambda: ['greenhouse:anthropic', 'greenhouse:databricks', 'greenhouse:mongodb', 'greenhouse:elastic', 'greenhouse:twilio', 'lever:palantir', 'ashby:cohere', 'ashby:openai', 'ashby:cursor'], min_length=1, max_length=100)

    @model_validator(mode='after')
    def validate_ranges(self):
        if self.experience_min > self.experience_max:
            raise ValueError('Experience minimum must not exceed maximum.')
        if self.date_mode == 'range' and (not self.date_from or not self.date_to or self.date_from > self.date_to):
            raise ValueError('Choose a valid start and end date.')
        for values in [self.roles,self.locations,self.required_skills,self.preferred_skills,self.excluded_companies,self.companies,self.sources]:
            if any(not item or len(item)>240 for item in values):
                raise ValueError('Filter values must contain 1 to 240 characters.')
        return self


class Credentials(Model):
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=12, max_length=256)
    name: str = Field(default='Job seeker', min_length=2, max_length=80)


RecoveryQuestion = Literal['nickname', 'teacher', 'trip', 'friend', 'concert']


class NewPassword(Model):
    password: str = Field(min_length=12, max_length=256)
    password_confirm: str = Field(min_length=12, max_length=256)

    @model_validator(mode='after')
    def matching_passwords(self):
        if self.password != self.password_confirm:
            raise ValueError('Passwords do not match.')
        from .auth import validate_password
        validate_password(self.password)
        return self


class Registration(Credentials, NewPassword):
    recovery_question: RecoveryQuestion
    recovery_answer: str = Field(min_length=4, max_length=256)

    @field_validator('recovery_answer')
    @classmethod
    def valid_answer(cls,value):
        from .auth import normalize_answer
        return normalize_answer(value)



class RecoverySetup(Model):
    current_password: str = Field(min_length=1, max_length=256)
    recovery_question: RecoveryQuestion
    recovery_answer: str = Field(min_length=4, max_length=256)

    @field_validator('recovery_answer')
    @classmethod
    def valid_answer(cls,value):
        from .auth import normalize_answer
        return normalize_answer(value)



class PasswordRecovery(NewPassword):
    email: str = Field(min_length=5, max_length=254)
    recovery_question: RecoveryQuestion
    recovery_answer: str = Field(min_length=4, max_length=256)

    @field_validator('recovery_answer')
    @classmethod
    def valid_answer(cls,value):
        from .auth import normalize_answer
        return normalize_answer(value)



class AdminPasswordReset(NewPassword):
    email: str = Field(min_length=5, max_length=254)
    current_password: str = Field(min_length=1, max_length=256)


class Message(Model):
    message: str = Field(min_length=2, max_length=4000)
    use_ai: bool = False


class AgentCreate(Model):
    name: str = Field(default='My job search', min_length=2, max_length=80)


class AgentConfirm(Model):
    profile: Profile


class FilterConfirm(Model):
    filters: Filters


class JobStatus(Model):
    status: Literal['new','saved','applied','interview','hidden']


class AccountUpdate(Model):
    name: str = Field(min_length=2, max_length=80)


class EmployerSubmission(Model):
    company: str = Field(min_length=2,max_length=120)
    url: str = Field(min_length=10,max_length=2000)
    notes: str = Field(default='',max_length=1000)


class SubmissionReview(Model):
    action: Literal['approve','reject']
    note: str = Field(default='',max_length=1000)
