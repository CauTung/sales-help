"""Pydantic schemas for structured Gemini responses."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ProspectReport(BaseModel):
    full_name: str
    linkedin_url: str
    role_and_company: str = Field(description="Format: Role @ Company")
    market: Literal["US", "AU", "CA", "OTHER"]
    segment: Literal[
        "Client", "Partner", "Personal", "Client & Personal", "Partner & Personal"
    ]
    priority: Literal["HIGH", "MEDIUM", "LOW"]
    wgt_quick_angle: str = Field(
        description="Tối đa 2 câu ngắn gọn bằng tiếng Việt nêu rõ lý do nên kết nối để quyết định trong 10 giây."
    )
    profile_overview: str = Field(
        description="Mục 1: Chức danh, công ty, kinh nghiệm. Mỗi ý bắt buộc gắn nhãn [Verified], [Inferred] hoặc [Unknown]."
    )
    company_intelligence: str = Field(
        description="Mục 2: Website, sản phẩm/dịch vụ, mô hình, quy mô, tech stack (nếu thấy). Gắn nhãn [Verified]/[Inferred]/[Unknown]."
    )
    recent_activities: str = Field(
        description="Mục 3: Tin tức, tuyển dụng, ra mắt sản phẩm, mở rộng gần đây. Nếu không có dữ liệu thì ghi rõ [Unknown], cấm bịa."
    )
    networking_opportunities: str = Field(
        description="Mục 4: Điểm giao nhau cụ thể giữa bài toán công ty họ và năng lực WGT."
    )
    personal_relevance: str = Field(
        description="Mục 5: Đánh giá giá trị networking cá nhân (góc nhìn, hành trình nghề nghiệp)."
    )
    wgt_business_relevance: str = Field(
        description="Mục 6: Đánh giá riêng khả năng trở thành khách hàng hoặc đối tác của WGT."
    )
    priority_assessment: str = Field(
        description="Mục 7: Chấm ngắn gọn 6 tiêu chí (Position, Company Fit, Market, Business Signals, WGT Relevance, Connection Reason) và lý do xếp mức Priority."
    )
    recommended_approach: str = Field(
        description="Mục 8: Góc tiếp cận đề xuất sau khi họ accept (không sales pitch)."
    )
    suggested_linkedin_message: str = Field(
        description=(
            "Mục 9 (Cột T): Tin nhắn LinkedIn đề xuất bằng TIẾNG ANH dựa trực tiếp trên mục 8 "
            "(recommended_approach). Mở đầu bằng tên riêng (First Name) của khách hàng từ full_name "
            "(ví dụ: 'Hi Alex,'), không tự bịa tên người gửi. Ngắn gọn, đúng trọng tâm (35–65 từ, "
            "2–3 câu ngắn), chỉ ra 1 điểm kết nối cụ thể đã [Verified] hoặc chủ đề chuyên môn chung. "
            "TUYỆT ĐỐI KHÔNG sales pitch, KHÔNG giới thiệu dịch vụ/công ty, KHÔNG xin lịch gọi, "
            "KHÔNG ẩn ý bán hàng (no agenda)."
        )
    )
    sources_and_verification: list[str] = Field(
        description="Mục 11: Danh sách các URL nguồn đã dùng để xác minh."
    )


class SuggestedMessageDraft(BaseModel):
    suggested_linkedin_message: str = Field(
        description=(
            "Tin nhắn LinkedIn đề xuất bằng TIẾNG ANH dựa trực tiếp trên mục 8 "
            "(8. Recommended Approach). Mở đầu bằng tên riêng (First Name) của khách hàng "
            "(ví dụ: 'Hi Alex,'), không tự bịa tên người gửi. Ngắn gọn, đúng trọng tâm (35–65 từ, "
            "2–3 câu ngắn), chỉ ra 1 điểm kết nối cụ thể đã [Verified] hoặc chủ đề chuyên môn chung. "
            "TUYỆT ĐỐI KHÔNG sales pitch, KHÔNG giới thiệu dịch vụ/công ty, KHÔNG xin lịch gọi, "
            "KHÔNG ẩn ý bán hàng (no agenda)."
        )
    )


class FollowUpDraft(BaseModel):
    latest_activity_summary: str = Field(
        description="Tóm tắt hoạt động/tin tức mới nhất vừa tìm được kèm nhãn [Verified] hoặc [Unknown]."
    )
    suggested_message: str = Field(
        description="Tin nhắn LinkedIn bằng tiếng Anh (60-90 từ), tự nhiên, cá nhân hóa, không bán hàng."
    )
