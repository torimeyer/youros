"""Tests for multi-image support in transform_image_messages and downstream adapters."""
from __future__ import annotations

import base64

import pytest

from routers.chat import transform_image_messages
from services.chat_programs import pictures_in
from services.chat_providers import _gemini_content_to_parts


def test_multiple_images_with_text_produces_ordered_blocks():
    messages = [
        {
            "role": "user",
            "content": "Compare these",
            "images": [
                "data:image/png;base64,AAA",
                "data:image/jpeg;base64,BBB",
            ],
        }
    ]

    result = transform_image_messages(messages)

    assert len(result) == 1
    assert result[0] == {
        "role": "user",
        "content": [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": "AAA"},
            },
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/jpeg", "data": "BBB"},
            },
            {"type": "text", "text": "Compare these"},
        ],
    }


@pytest.mark.parametrize("empty_content", ["", "   \n\t ", "[images]"])
def test_multiple_images_without_real_text_uses_plural_default_prompt(empty_content):
    messages = [
        {
            "role": "user",
            "content": empty_content,
            "images": [
                "data:image/png;base64,AAA",
                "data:image/webp;base64,BBB",
            ],
        }
    ]

    result = transform_image_messages(messages)

    assert len(result) == 1
    blocks = result[0]["content"]
    assert isinstance(blocks, list)
    assert len(blocks) == 3
    assert blocks[0] == {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": "AAA"},
    }
    assert blocks[1] == {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/webp", "data": "BBB"},
    }
    assert blocks[2] == {
        "type": "text",
        "text": "The user pasted these images. Describe what you see.",
    }


def test_single_legacy_image_field_remains_backward_compatible():
    messages = [
        {
            "role": "user",
            "content": "",
            "image": "data:image/png;base64,AAA",
        }
    ]

    result = transform_image_messages(messages)

    assert result == [
        {
            "role": "user",
            "content": [
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/png", "data": "AAA"},
                },
                {
                    "type": "text",
                    "text": "The user pasted this image. Describe what you see.",
                },
            ],
        }
    ]


def test_both_images_and_image_present_prefers_images_without_duplication():
    messages = [
        {
            "role": "user",
            "content": "Check this",
            "images": ["data:image/png;base64,AAA"],
            "image": "data:image/png;base64,AAA",
        },
        {
            "role": "user",
            "content": "Check both",
            "images": [
                "data:image/png;base64,AAA",
                "data:image/jpeg;base64,BBB",
            ],
            "image": "data:image/png;base64,AAA",
        },
    ]

    result = transform_image_messages(messages)

    first_images = [b for b in result[0]["content"] if b["type"] == "image"]
    assert len(first_images) == 1
    assert first_images[0]["source"]["data"] == "AAA"

    second_images = [b for b in result[1]["content"] if b["type"] == "image"]
    assert len(second_images) == 2
    assert [b["source"]["data"] for b in second_images] == ["AAA", "BBB"]


def test_invalid_entries_in_images_are_safely_skipped():
    messages = [
        {
            "role": "user",
            "content": "Only one valid",
            "images": [
                "https://example.com/not-data-uri.png",
                "data:image/png;base64_missing_comma",
                "data:;base64,NO_MIME",
                "data:image/png;base64,",
                "",
                None,
                123,
                "data:image/png;base64,VALID",
            ],
        },
        {
            "role": "user",
            "content": "No valid images",
            "images": [
                "https://example.com/a.png",
                "data:image/png;base64_no_comma",
            ],
        },
    ]

    result = transform_image_messages(messages)

    assert result[0] == {
        "role": "user",
        "content": [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": "VALID"},
            },
            {"type": "text", "text": "Only one valid"},
        ],
    }
    assert result[1] == {
        "role": "user",
        "content": "No valid images",
    }


def test_preserves_source_model_on_multi_image_message():
    messages = [
        {
            "role": "user",
            "content": "Compare these",
            "images": [
                "data:image/png;base64,AAA",
                "data:image/jpeg;base64,BBB",
            ],
            "model": "claude-sonnet-4-5",
        }
    ]

    result = transform_image_messages(messages)

    assert result[0]["model"] == "claude-sonnet-4-5"
    assert len([b for b in result[0]["content"] if b["type"] == "image"]) == 2


def test_downstream_compatibility_with_pictures_in_and_gemini_parts():
    raw_one = b"fake-png-bytes-1"
    raw_two = b"fake-jpeg-bytes-2"
    b64_one = base64.b64encode(raw_one).decode("ascii")
    b64_two = base64.b64encode(raw_two).decode("ascii")

    messages = [
        {
            "role": "user",
            "content": "Compare both pictures",
            "images": [
                f"data:image/png;base64,{b64_one}",
                f"data:image/jpeg;base64,{b64_two}",
            ],
        }
    ]

    transformed = transform_image_messages(messages)

    pics = pictures_in(transformed)
    assert len(pics) == 2
    assert pics[0]["source"]["media_type"] == "image/png"
    assert pics[0]["source"]["data"] == b64_one
    assert pics[1]["source"]["media_type"] == "image/jpeg"
    assert pics[1]["source"]["data"] == b64_two

    parts = _gemini_content_to_parts(transformed[0]["content"])
    inline_parts = [p for p in parts if getattr(p, "inline_data", None) is not None]
    text_parts = [p for p in parts if getattr(p, "text", None)]

    assert len(inline_parts) == 2
    assert inline_parts[0].inline_data.mime_type == "image/png"
    assert inline_parts[0].inline_data.data == raw_one
    assert inline_parts[1].inline_data.mime_type == "image/jpeg"
    assert inline_parts[1].inline_data.data == raw_two
    assert [p.text for p in text_parts] == ["Compare both pictures"]
