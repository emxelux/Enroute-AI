from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from dotenv import load_dotenv

import os
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from langgraph.checkpoint.postgres import PostgresSaver

from agents.graph import (
    CheckpointUnavailableError,
    create_travel_graph,
    run_travel_agent,
)
from auth import create_access_token, get_current_user, hash_password, verify_password
from database import get_checkpointer_url, get_db
from models import User
from schemas import (
    LoginRequest,
    RegisterRequest,
    TokenResponse,
    TravelChatRequest,
    TravelChatResponse,
    UserResponse,
)



DATABASE_URL = os.getenv("DATABASE_URL")


auth_router = APIRouter(prefix="/auth", tags=["authentication"])
travel_router = APIRouter(prefix="/travel", tags=["travel"])


@auth_router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
def register_user(payload: RegisterRequest, db: Session = Depends(get_db)):
    email = str(payload.email).casefold()
    existing_user = db.scalar(select(User).where(User.email == email))
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    user = User(
        given_name=payload.given_name,
        family_name=payload.family_name,
        email=email,
        phone=payload.phone,
        city=payload.city,
        state_province=payload.state_province,
        country=payload.country,
        password_hash=hash_password(payload.password.get_secret_value()),
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        ) from None
    db.refresh(user)
    return user


@auth_router.post("/login", response_model=TokenResponse)
def login_user(payload: LoginRequest, db: Session = Depends(get_db)):
    email = str(payload.email).casefold()
    user = db.scalar(select(User).where(User.email == email))
    if user is None or not verify_password(
        payload.password.get_secret_value(),
        user.password_hash,
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return TokenResponse(access_token=create_access_token(user.id))


@auth_router.get("/me", response_model=UserResponse)
def get_my_profile(current_user: User = Depends(get_current_user)):
    return current_user


@travel_router.post("/chat", response_model=TravelChatResponse)
def travel_chat(
    payload: TravelChatRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
):
    conversation_id = payload.conversation_id or uuid4()
    thread_id = f"user:{current_user.id}:conversation:{conversation_id}"
    user_profile = {
        "given_name": current_user.given_name,
        "family_name": current_user.family_name,
        "email": current_user.email,
        "phone": current_user.phone,
        "city": current_user.city,
        "state_province": current_user.state_province,
        "country": current_user.country,
    }

    try:
        result = run_travel_agent(
            payload.message,
            thread_id=thread_id,
            user_id=current_user.id,
            user_country=current_user.country,
            user_profile=user_profile,
            graph=request.app.state.travel_graph,
        )
    except CheckpointUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Conversation storage is temporarily unavailable. Please try again.",
        ) from exc
    pending_interrupts = result.get("__interrupt__", [])
    interrupt_value = pending_interrupts[0].value if pending_interrupts else None
    messages = result.get("messages", [])
    latest_assistant_message = next(
        (
            message.content
            for message in reversed(messages)
            if getattr(message, "type", None) == "ai"
        ),
        None,
    )
    if not isinstance(latest_assistant_message, (str, type(None))):
        latest_assistant_message = str(latest_assistant_message)

    flight_results = result.get("flight_results")
    flight_options = None
    if flight_results is not None:
        flight_options = [
            {
                key: value
                for key, value in offer.items()
                if key != "passengers" and not key.startswith("_")
            }
            for offer in flight_results
        ]

    if interrupt_value is not None:
        response_status = "needs_input"
    elif result.get("flight_hold_created"):
        response_status = "hold_created"
    else:
        response_status = "completed"

    return TravelChatResponse(
        conversation_id=conversation_id,
        status=response_status,
        message=latest_assistant_message,
        interrupt=interrupt_value,
        flight_options=flight_options,
        flight_order=result.get("flight_order"),
        flight_hold_created=bool(result.get("flight_hold_created")),
    )


def create_app(graph_override=None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pool = ConnectionPool(
            conninfo=DATABASE_URL,
            min_size=0,
            max_size=5,
            max_idle=600,
            max_lifetime=1800,
            check=ConnectionPool.check_connection,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
            },
            open=False,
        )

        pool.open(wait=True)

        try:
            checkpointer = PostgresSaver(pool)
            checkpointer.setup()

            app.state.travel_graph = create_travel_graph(
                checkpointer=checkpointer
            )

            yield

        finally:
            pool.close()

    app = FastAPI(title="Enroute AI", lifespan=lifespan)
    app.include_router(auth_router)
    app.include_router(travel_router)
    app.add_middleware(
    CORSMiddleware,
    allow_origins={"*"},
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

    return app


app = create_app()