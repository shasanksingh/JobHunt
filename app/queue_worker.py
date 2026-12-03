"""Private Vercel-generated subscriber; no browser-accessible callback endpoint."""
from pydantic import BaseModel, ConfigDict, Field, field_validator
from vercel.queue import Topic, subscribe
from . import db, runtime


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    run_id: str = Field(pattern=r'^[a-f0-9]{32}$')


searches = Topic[SearchRequest]('jobhunt-searches')


@subscribe(topic=searches, consumer_group='jobhunt-search-worker', retry_after=60, max_concurrency=3)
async def run_search(request: SearchRequest) -> None:
    runtime.validate()
    db.check_schema()
    from .search_queue import process
    await process(request.run_id)


class InventoryRequest(BaseModel):
    model_config=ConfigDict(extra='forbid')
    source:str|None=Field(default=None,max_length=240)
    day:str=Field(pattern=r'^\d{4}-\d{2}-\d{2}$')
    offset:int=Field(default=0,ge=0,le=100000)
    generation:str=Field(default='',max_length=64)
    checkpoint:dict|None=None
    part:int=Field(default=0,ge=0,le=250)
    failures:int=Field(default=0,ge=0)

    @field_validator('source')
    @classmethod
    def source_is_public(cls,value):
        if value is not None:
            from .sources import validate_source
            validate_source(value)
        return value

    @field_validator('checkpoint')
    @classmethod
    def bounded_checkpoint(cls,value):
        import json
        if value is not None and len(json.dumps(value))>4096:raise ValueError('Inventory checkpoint exceeds the queue payload budget.')
        return value


inventory_requests=Topic[InventoryRequest]('jobhunt-inventory')


@subscribe(topic=inventory_requests,consumer_group='jobhunt-inventory-worker',retry_after=300,max_concurrency=2)
async def run_inventory(request:InventoryRequest)->None:
    runtime.validate();db.check_schema()
    from .inventory import refresh
    await refresh(request)
