from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, Field, ConfigDict
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import SQLAlchemyError
import pandas as pd
import numpy as np
import re
import uuid
from datetime import date, datetime, time
from decimal import Decimal
from app.core.config import settings
from app.core.security import TokenData, get_current_user
from app.core.tracing import add_trace_metadata, add_trace_tags, traced

router = APIRouter()


def _trace_connect_inputs(inputs: dict) -> dict:
    """Never send connection strings (they contain credentials) to LangSmith."""
    request = inputs.get("request")
    return {"db_type": getattr(request, "db_type", None)}


def _trace_load_table_inputs(inputs: dict) -> dict:
    """Only non-sensitive table metadata - connection string is excluded."""
    request = inputs.get("request")
    return {
        "db_type": getattr(request, "db_type", None),
        "table": getattr(request, "table", None),
        "schema": getattr(request, "table_schema", None),
        "limit": getattr(request, "limit", None),
    }

ALLOWED_PROTOCOLS = {
    "postgresql": ["postgresql://", "postgresql+psycopg2://"],
    "mysql": ["mysql://", "mysql+pymysql://"],
    "sqlite": ["sqlite:///"],
}

PRIVATE_IP_PATTERN = re.compile(
    r"@(localhost|127\.\d+\.\d+\.\d+|10\.\d+\.\d+\.\d+|192\.168\.\d+\.\d+|172\.(1[6-9]|2\d|3[01])\.\d+\.\d+|0\.0\.0\.0)"
)


def validate_connection_string(conn_str: str, db_type: str):
    db_type = db_type.lower()
    if db_type not in ALLOWED_PROTOCOLS:
        raise HTTPException(status_code=400, detail=f"Unsupported database type: {db_type}. Allowed: {', '.join(ALLOWED_PROTOCOLS)}")

    if not any(conn_str.startswith(proto) for proto in ALLOWED_PROTOCOLS[db_type]):
        raise HTTPException(status_code=400, detail=f"Connection string must start with {' or '.join(ALLOWED_PROTOCOLS[db_type])}")

    if db_type == "sqlite" and (".." in conn_str or conn_str.startswith("sqlite:////") or "/etc/" in conn_str or "/proc/" in conn_str):
        raise HTTPException(status_code=400, detail="Invalid SQLite path")

    if db_type != "sqlite" and settings.ENVIRONMENT != "development":
        if PRIVATE_IP_PATTERN.search(conn_str):
            raise HTTPException(status_code=400, detail="Connections to private/internal networks are not allowed")


class ConnectRequest(BaseModel):
    connection_string: str
    db_type: str


@router.post("")
@traced(name="api.connect_database", run_type="chain", process_inputs=_trace_connect_inputs)
def connect_database(request: ConnectRequest, token_data: TokenData = Depends(get_current_user)):
    if not request.connection_string:
        raise HTTPException(status_code=400, detail="connection_string is required")

    add_trace_tags("api", "database")
    add_trace_metadata(db_type=request.db_type)
    try:
        conn_str = request.connection_string.strip()
        validate_connection_string(conn_str, request.db_type)

        if request.db_type:
            db_type = request.db_type.lower()
            if db_type.startswith("postgres"):
                if "+" not in conn_str and conn_str.startswith("postgresql://"):
                    conn_str = conn_str.replace("postgresql://", "postgresql+psycopg2://", 1)
            elif db_type.startswith("mysql"):
                if "+" not in conn_str and conn_str.startswith("mysql://"):
                    conn_str = conn_str.replace("mysql://", "mysql+pymysql://", 1)
            elif db_type.startswith("sqlite"):

                pass

        engine = create_engine(conn_str, pool_pre_ping=True, connect_args={"connect_timeout": 10})
        with engine.connect() as conn:
            inspector = inspect(conn)
            tables = inspector.get_table_names()

        return {
            "db_type": request.db_type,
            "tables": tables,
            "message": "Connection successful",
        }
    
    except SQLAlchemyError as e:
        raise HTTPException(status_code=400, detail=f"Database connection failed: {str(e)}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Unexpected error: {str(e)}")


class LoadTableRequest(BaseModel):
    connection_string: str
    db_type: str
    table: str
    table_schema: str | None = Field(None, alias="schema")
    limit: int | None = 10000

    model_config = ConfigDict(populate_by_name=True)


@router.post("/load-table")
@traced(name="api.load_table", run_type="chain", process_inputs=_trace_load_table_inputs)
def load_table(request: LoadTableRequest, token_data: TokenData = Depends(get_current_user)):
    if not request.connection_string or not request.table:
        raise HTTPException(status_code=400, detail="connection_string and table are required")

    add_trace_tags("api", "database")
    add_trace_metadata(db_type=request.db_type, table=request.table, schema=request.table_schema, limit=request.limit)

    
    conn_str = request.connection_string.strip()
    validate_connection_string(conn_str, request.db_type)
    db_type = (request.db_type or "").lower()
    if db_type.startswith("postgres"):
        if "+" not in conn_str and conn_str.startswith("postgresql://"):
            conn_str = conn_str.replace("postgresql://", "postgresql+psycopg2://", 1)
    elif db_type.startswith("mysql"):
        if "+" not in conn_str and conn_str.startswith("mysql://"):
            conn_str = conn_str.replace("mysql://", "mysql+pymysql://", 1)

    try:
        print(f"[load-table] Connecting with: {db_type}")
        engine = create_engine(conn_str, pool_pre_ping=True, connect_args={"connect_timeout": 10})
        with engine.connect() as conn: 
           
            from sqlalchemy import MetaData, Table, select
            metadata = MetaData()
            try:
                table_obj = Table(request.table, metadata, schema=request.table_schema, autoload_with=conn)
            except Exception as e:
                raise HTTPException(status_code=400, detail=f"Table not found or inaccessible: {str(e)}")

            stmt = select(table_obj)
            if request.limit and request.limit > 0: 
                stmt = stmt.limit(int(request.limit))

            print(f"[load-table] Executing reflected select with limit={request.limit}")
            df = pd.read_sql(stmt, conn)
            print(f"[load-table] Got {len(df)} rows, {len(df.columns)} columns")

        if df.empty:
            raise HTTPException(status_code=400, detail="Selected table returned no rows")

        if len(df.columns) > 200:
            raise HTTPException(status_code=400, detail=f"Table has too many columns ({len(df.columns)}). Maximum is 200")

     
        def _to_jsonable(v):
            if isinstance(v, (pd.Timestamp, datetime, date, time)):
                try:
                    return v.isoformat()
                except Exception:
                    return str(v)
            if isinstance(v, Decimal):
                try:
                    return float(v)
                except Exception:
                    return str(v)
            return v

        df = df.map(_to_jsonable)
        df = df.replace([np.inf, -np.inf], np.nan)
        df = df.astype(object).where(pd.notnull(df), None)

    
        from app.core.job_manager_file import create_job, save_job_data
        job_id = str(uuid.uuid4())
        create_job(job_id)
        payload = {
            "source": "database",
            "table": request.table,
            "schema": request.table_schema,
            "db_type": request.db_type,
            "filename": f"{request.table}.csv",
            "data": df.to_dict(orient="list"),
        }
        save_job_data(job_id, payload)

        print(f"[load-table] Successfully created job: {job_id}")
        return {"job_id": job_id, "rows": len(df), "columns": list(df.columns)}
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        print(f"[load-table] SQLAlchemy error: {str(e)}")
        raise HTTPException(status_code=400, detail=f"Database error: {str(e)}")
    except Exception as e:
        print(f"[load-table] Unexpected error: {str(e)}")
        import traceback
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Unexpected error: {str(e)}")
