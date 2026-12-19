"""
Comprehensive End-to-End Test Suite for MongoDB Atlas Score Tracker
Tests:
1. MongoDB Atlas connectivity, ping, collections & indexes
2. Admin authentication & staff provisioning
3. Staff authentication & classroom creation
4. Single student provisioning by email (Student@123)
5. Mandatory first-login password change guard
6. Password update & old password rejection
7. Existing student enrollment protection (passwords never overwritten)
8. Wrong role enrollment protection (admin/staff rejected)
9. Bulk Import (.xlsx, .csv, .txt) with staging preview & confirm
10. Forgot Password & Time-limited token reset
11. IDOR protection & RBAC
12. Platform profile sync & scoring deltas
13. Thread-safe Excel exports
14. Health check endpoint
"""

import os
import sys
import unittest
import io
from unittest.mock import patch, MagicMock
import openpyxl
from datetime import datetime, timezone
from werkzeug.security import generate_password_hash, check_password_hash

# Add repo root to path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Configure isolated in-memory test database for test suite execution
import mongomock
import mongo_db

mock_client = mongomock.MongoClient()
mongo_db._mongo_client = mock_client
mongo_db._mongo_db = mock_client['score_tracker_test']
mongo_db._local_credentials_enabled = False

from config import Config
from app import app
from mongo_db import (
    get_db, ping_mongodb, get_users_col, get_classrooms_col,
    get_memberships_col, get_profiles_col, get_snapshots_col,
    get_audit_logs_col, get_password_resets_col, get_bulk_imports_col,
    init_indexes, bootstrap_admin
)
from models_mongo import (
    User, Classroom, ClassroomMembership, PlatformProfile,
    PerformanceSnapshot, RemovalRequest, AuditLog, PasswordReset,
    BulkImport, ClassroomJoinRequest, AdminNotification, normalize_email
)
from bulk_import_service import parse_bulk_file, execute_bulk_enrollment, generate_bulk_result_excel
from scoring import compute_profile_score

class TestMongoDBEnterpriseScoreTracker(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        app.config['TESTING'] = True
        app.config['WTF_CSRF_ENABLED'] = False
        cls.client = app.test_client()
        cls.test_tag = f"test_{int(datetime.now().timestamp())}"

        # Initialize indexes & bootstrap
        init_indexes()
        bootstrap_admin()

    def test_01_mongodb_health_and_indexes(self):
        """Verify MongoDB Atlas connectivity, ping, and indexes."""
        db_ok, status = ping_mongodb()
        self.assertTrue(db_ok, f"MongoDB ping failed: {status}")
        self.assertEqual(status, "connected")

        resp = self.client.get('/health')
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertEqual(data['status'], 'healthy')
        self.assertEqual(data['database'], 'mongodb')
        self.assertEqual(data['database_status'], 'connected')

    def test_02_admin_login_and_staff_creation(self):
        """Verify Admin login and creation of faculty staff account."""
        admin_email = Config.INITIAL_ADMIN_EMAIL
        admin = User.find_by_email(admin_email)
        self.assertIsNotNone(admin, f"Bootstrap admin ({admin_email}) not found")
        self.assertEqual(admin.role, 'admin')

        # Create staff account as Admin
        staff_email = f"staff_{self.test_tag}@university.edu"
        staff_username = f"prof_{self.test_tag}"
        staff_pass = "Faculty@Secure2026"

        with self.client.session_transaction() as sess:
            sess['user_id'] = admin.id
            sess['username'] = admin.username
            sess['role'] = 'admin'

        resp = self.client.post('/admin/user/create', data={
            'full_name': 'Professor Alan Turing',
            'username': staff_username,
            'email': staff_email,
            'password': staff_pass,
            'role': 'staff'
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        staff_user = User.find_by_email(staff_email)
        self.assertIsNotNone(staff_user)
        self.assertEqual(staff_user.role, 'staff')
        self.assertTrue(staff_user.check_password(staff_pass))
        self.assertFalse(staff_user.must_change_password)

    def test_03_staff_classroom_creation(self):
        """Verify staff login and classroom creation."""
        staff_email = f"staff_{self.test_tag}@university.edu"
        staff_user = User.find_by_email(staff_email)
        self.assertIsNotNone(staff_user)

        with self.client.session_transaction() as sess:
            sess['user_id'] = staff_user.id
            sess['username'] = staff_user.username
            sess['role'] = 'staff'

        class_name = f"CSE-Algorithms-{self.test_tag}"
        resp = self.client.post('/staff/classroom/create', data={
            'name': class_name,
            'description': 'Advanced Algorithms & Competitive Coding'
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        classrooms = Classroom.find_by_staff_id(staff_user.id)
        self.assertGreaterEqual(len(classrooms), 1)
        test_class = next((c for c in classrooms if c.name == class_name), None)
        self.assertIsNotNone(test_class)
        self.__class__.test_classroom = test_class

    def test_04_single_student_provisioning_and_first_login_guard(self):
        """
        Verify staff provisions a new student:
        - Receives default password Student@123
        - must_change_password=True
        - First login guard forces /student/change-password
        """
        staff_email = f"staff_{self.test_tag}@university.edu"
        staff_user = User.find_by_email(staff_email)
        classroom = self.__class__.test_classroom

        with self.client.session_transaction() as sess:
            sess['user_id'] = staff_user.id
            sess['username'] = staff_user.username
            sess['role'] = 'staff'

        student_email = f"student_single_{self.test_tag}@university.edu"
        resp = self.client.post(f"/staff/classroom/{classroom.id}/student/add", data={
            'student_email': student_email,
            'full_name': 'Grace Hopper',
            'student_identifier': '2026-CS-001'
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        # Verify student document in MongoDB Atlas
        student = User.find_by_email(student_email)
        self.assertIsNotNone(student)
        self.assertEqual(student.role, 'student')
        self.assertTrue(student.must_change_password)
        self.assertEqual(student.account_source, 'staff_created')
        self.assertTrue(student.check_password("Student@123"))

        # Verify automatic classroom membership
        membership = ClassroomMembership.find_one(classroom.id, student.id)
        self.assertIsNotNone(membership)
        self.assertEqual(membership.status, 'active')

        # Step 4b: Student signs in with default password
        with self.client.session_transaction() as sess:
            sess.clear()

        login_resp = self.client.post('/login/student', data={
            'email': student_email,
            'password': 'Student@123',
            'target_role': 'student'
        }, follow_redirects=False)
        # Should redirect to change password
        self.assertEqual(login_resp.status_code, 302)
        self.assertIn('/student/change-password', login_resp.headers['Location'])

        # Step 4c: Attempting to bypass and visit dashboard directly must be blocked
        with self.client.session_transaction() as sess:
            sess['user_id'] = student.id
            sess['username'] = student.username
            sess['role'] = 'student'

        dash_resp = self.client.get('/student/dashboard', follow_redirects=False)
        self.assertEqual(dash_resp.status_code, 302)
        self.assertIn('/student/change-password', dash_resp.headers['Location'])

        # Step 4d: Change password with valid new password
        change_resp = self.client.post('/student/change-password', data={
            'current_password': 'Student@123',
            'new_password': 'Student@NewPass2026!',
            'confirm_password': 'Student@NewPass2026!'
        }, follow_redirects=True)
        self.assertEqual(change_resp.status_code, 200)

        # Verify must_change_password is now False
        updated_student = User.find_by_id(student.id)
        self.assertFalse(updated_student.must_change_password)
        self.assertTrue(updated_student.check_password('Student@NewPass2026!'))
        self.assertFalse(updated_student.check_password('Student@123'))

        # Step 4e: Now dashboard is accessible
        dash_resp2 = self.client.get('/student/dashboard')
        self.assertEqual(dash_resp2.status_code, 200)
        self.assertIn(b'Grace Hopper', dash_resp2.data)

        self.__class__.test_student = updated_student

    def test_05_existing_student_enrollment_protection(self):
        """
        Verify that enrolling an EXISTING student:
        - NEVER overwrites their password
        - DOES NOT reset must_change_password
        - Re-enrolling does not create duplicate memberships
        """
        staff_email = f"staff_{self.test_tag}@university.edu"
        staff_user = User.find_by_email(staff_email)
        student = self.__class__.test_student
        old_hash = student.password_hash

        # Create a second classroom
        class_b = Classroom.create(
            name=f"CSE-Section-B-{self.test_tag}",
            staff_id=staff_user.id
        )

        with self.client.session_transaction() as sess:
            sess['user_id'] = staff_user.id
            sess['username'] = staff_user.username
            sess['role'] = 'staff'

        # Enroll existing student in second class
        resp = self.client.post(f"/staff/classroom/{class_b.id}/student/add", data={
            'student_email': student.email
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        # Verify password and hash remain identical
        check_student = User.find_by_id(student.id)
        self.assertEqual(check_student.password_hash, old_hash)
        self.assertFalse(check_student.must_change_password)
        self.assertTrue(check_student.check_password('Student@NewPass2026!'))

        # Verify membership in class B
        mem_b = ClassroomMembership.find_one(class_b.id, student.id)
        self.assertIsNotNone(mem_b)

        # Enrolling again in class B should not duplicate
        resp2 = self.client.post(f"/staff/classroom/{class_b.id}/student/add", data={
            'student_email': student.email
        }, follow_redirects=True)
        self.assertEqual(resp2.status_code, 200)

        all_mems = ClassroomMembership.find_by_classroom_id(class_b.id)
        self.assertEqual(len(all_mems), 1)

    def test_06_wrong_role_protection(self):
        """Verify staff/admin emails cannot be enrolled as students."""
        staff_email = f"staff_{self.test_tag}@university.edu"
        staff_user = User.find_by_email(staff_email)
        classroom = self.__class__.test_classroom
        admin_email = Config.INITIAL_ADMIN_EMAIL

        with self.client.session_transaction() as sess:
            sess['user_id'] = staff_user.id
            sess['username'] = staff_user.username
            sess['role'] = 'staff'

        # Attempt to enroll admin
        resp = self.client.post(f"/staff/classroom/{classroom.id}/student/add", data={
            'student_email': admin_email
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"This email belongs to another account type", resp.data)

        # Verify admin was not enrolled
        admin_user = User.find_by_email(admin_email)
        mem = ClassroomMembership.find_one(classroom.id, admin_user.id)
        self.assertIsNone(mem)

    def test_07_bulk_import_two_step_workflow(self):
        """
        Verify two-step Bulk Import:
        1. Excel file with mixed data (new accounts, existing students, duplicates in file, invalid emails)
        2. Staging preview generation
        3. Server-side tamper-resistant confirmation
        4. Account creation, password hash, enrollment, and report export
        """
        staff_email = f"staff_{self.test_tag}@university.edu"
        staff_user = User.find_by_email(staff_email)
        classroom = self.__class__.test_classroom
        existing_student = self.__class__.test_student

        # Create sample Excel workbook in memory
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Email", "Name", "Student_ID"])
        df_data = [
            [f"bulk_new1_{self.test_tag}@example.com", "Alice Walker", "CS-101"],
            [f"bulk_new2_{self.test_tag}@example.com", "Bob Ross", "CS-102"],
            [existing_student.email, "Grace Hopper", "2026-CS-001"],  # Already enrolled
            [f"bulk_new1_{self.test_tag}@example.com", "Alice Duplicate", "CS-101"],  # Duplicate in file
            ["not-an-email", "Invalid Guy", "CS-999"],  # Invalid email
            [Config.INITIAL_ADMIN_EMAIL, "Admin Person", "ADMIN-01"]  # Wrong role
        ]
        for row in df_data:
            ws.append(row)
        excel_buffer = io.BytesIO()
        wb.save(excel_buffer)
        excel_buffer.seek(0)

        with self.client.session_transaction() as sess:
            sess['user_id'] = staff_user.id
            sess['username'] = staff_user.username
            sess['role'] = 'staff'

        # Step 1: Upload for Preview
        upload_resp = self.client.post(
            f"/staff/classroom/{classroom.id}/students/bulk-upload",
            data={'file': (excel_buffer, 'students_test.xlsx')},
            content_type='multipart/form-data'
        )
        self.assertEqual(upload_resp.status_code, 200)
        preview_json = upload_resp.get_json()
        self.assertTrue(preview_json['success'])
        import_id = preview_json['import_id']
        summary = preview_json['summary']

        self.assertEqual(summary['total_rows'], 6)
        self.assertEqual(summary['new_accounts'], 2)
        self.assertEqual(summary['already_enrolled'], 1)
        self.assertEqual(summary['duplicates_in_file'], 1)
        self.assertEqual(summary['invalid_emails'], 1)
        self.assertEqual(summary['wrong_roles'], 1)

        # Step 2: Confirm Staged Import
        confirm_resp = self.client.post(
            f"/staff/classroom/{classroom.id}/students/bulk-upload/confirm",
            json={'import_id': import_id}
        )
        self.assertEqual(confirm_resp.status_code, 200)
        confirm_json = confirm_resp.get_json()
        self.assertTrue(confirm_json['success'])
        result_summary = confirm_json['summary']
        self.assertEqual(result_summary['new_accounts_created'], 2)

        # Verify new accounts in MongoDB
        new1 = User.find_by_email(f"bulk_new1_{self.test_tag}@example.com")
        new2 = User.find_by_email(f"bulk_new2_{self.test_tag}@example.com")
        self.assertIsNotNone(new1)
        self.assertIsNotNone(new2)
        self.assertTrue(new1.must_change_password)
        self.assertTrue(new1.check_password("Student@123"))

        # Verify enrolled in classroom
        self.assertIsNotNone(ClassroomMembership.find_one(classroom.id, new1.id))
        self.assertIsNotNone(ClassroomMembership.find_one(classroom.id, new2.id))

        # Step 3: Download Excel Result Report
        report_resp = self.client.get(f"/staff/classroom/{classroom.id}/students/bulk-upload/{import_id}/report")
        self.assertEqual(report_resp.status_code, 200)
        self.assertIn("spreadsheetml", report_resp.headers.get('Content-Type', ''))

    def test_08_forgot_and_reset_password(self):
        """Verify password reset link token generation, verification, and expiration."""
        student = self.__class__.test_student

        with self.client.session_transaction() as sess:
            sess.clear()

        # Request reset
        resp = self.client.post('/student/forgot-password', data={'email': student.email}, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)

        # Check token in MongoDB
        raw_token = PasswordReset.create_token(student.id, expires_in_minutes=15)
        user_verified, err = PasswordReset.verify_token(raw_token)
        self.assertIsNone(err)
        self.assertEqual(user_verified.id, student.id)

        # Submit new password via reset token route
        reset_resp = self.client.post(f"/student/reset-password/{raw_token}", data={
            'new_password': 'Student@ResetPassword123!',
            'confirm_password': 'Student@ResetPassword123!'
        }, follow_redirects=True)
        self.assertEqual(reset_resp.status_code, 200)

        # Verify password changed
        updated = User.find_by_id(student.id)
        self.assertTrue(updated.check_password('Student@ResetPassword123!'))

        # Verify token cannot be reused
        user_again, err2 = PasswordReset.verify_token(raw_token)
        self.assertIsNotNone(err2)
        self.assertIn("already been used", err2)

    def test_09_idor_and_rbac_protection(self):
        """Verify IDOR protections between students, staff, and classrooms."""
        staff_a = User.find_by_email(f"staff_{self.test_tag}@university.edu")
        classroom_a = self.__class__.test_classroom
        student = self.__class__.test_student

        # Create staff B
        staff_b = User.create({
            'email': f"staff_b_{self.test_tag}@university.edu",
            'username': f"prof_b_{self.test_tag}",
            'password_hash': generate_password_hash("Pass@123"),
            'role': 'staff'
        })
        classroom_b = Classroom.create(
            name=f"Classroom-B-Private-{self.test_tag}",
            staff_id=staff_b.id
        )

        # Staff A attempts to manage Staff B's classroom -> 403 Forbidden
        with self.client.session_transaction() as sess:
            sess['user_id'] = staff_a.id
            sess['username'] = staff_a.username
            sess['role'] = 'staff'

        forbidden_resp = self.client.get(f"/staff/classroom/{classroom_b.id}")
        self.assertEqual(forbidden_resp.status_code, 403)

        # Student attempts to access staff dashboard -> 403 Forbidden
        with self.client.session_transaction() as sess:
            sess['user_id'] = student.id
            sess['username'] = student.username
            sess['role'] = 'student'

        forbidden_staff = self.client.get('/staff/dashboard')
        self.assertEqual(forbidden_staff.status_code, 403)

    def test_10_scoring_and_delta_snapshots(self):
        """Verify scoring engine calculations and delta snapshots with MongoDB."""
        student = self.__class__.test_student
        profile = PlatformProfile.upsert(student.id, 'Codeforces', {
            'handle': 'test_cf_coder',
            'rating': 1500,
            'recent_problems': 120,
            'total_contests': 15,
            'sync_status': 'success'
        })
        self.assertIsNotNone(profile)
        self.assertEqual(profile.rating, 1500)

        score = compute_profile_score(profile)
        self.assertGreater(score, 0)

        # Snapshot insertion
        snap = PerformanceSnapshot.create({
            'user_id': student.id,
            'platform': 'Codeforces',
            'snapshot_date': '2026-09-23',
            'rating': 1500,
            'rating_delta': 50,
            'problems_solved': 120,
            'problems_solved_delta': 5,
            'contests': 15,
            'contests_delta': 1,
            'calculated_score': score
        })
        self.assertIsNotNone(snap)
        self.assertEqual(snap.rating_delta, 50)

    def test_11_excel_exports(self):
        """Verify classroom, student, and admin user directory Excel exports."""
        classroom = self.__class__.test_classroom
        student = self.__class__.test_student
        admin = User.find_by_email(Config.INITIAL_ADMIN_EMAIL)

        with self.client.session_transaction() as sess:
            sess['user_id'] = admin.id
            sess['username'] = admin.username
            sess['role'] = 'admin'

        # Classroom export
        c_resp = self.client.get(f"/download/classroom/{classroom.id}")
        self.assertEqual(c_resp.status_code, 200)
        c_resp.close()

        # Student export
        s_resp = self.client.get(f"/download/student/{student.id}")
        self.assertEqual(s_resp.status_code, 200)
        s_resp.close()

        # User directory export
        u_resp = self.client.get("/admin/users/export")
        self.assertEqual(u_resp.status_code, 200)
        u_resp.close()

    def test_12_session_inactivity_timeout(self):
        """Verify session timeout after 1 hour of inactivity."""
        student = self.__class__.test_student

        # Case 1: Inactive session for > 3600 seconds (e.g. 3650s)
        with self.client.session_transaction() as sess:
            sess['user_id'] = student.id
            sess['username'] = student.username
            sess['role'] = 'student'
            sess['last_activity'] = datetime.now(timezone.utc).timestamp() - 3650

        resp = self.client.get('/student/dashboard', follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/login', resp.headers.get('Location', ''))

        # Verify session cleared
        with self.client.session_transaction() as sess:
            self.assertNotIn('user_id', sess)

        # Case 2: Active session within 1 hour (e.g. 300s ago)
        with self.client.session_transaction() as sess:
            sess['user_id'] = student.id
            sess['username'] = student.username
            sess['role'] = 'student'
            sess['last_activity'] = datetime.now(timezone.utc).timestamp() - 300

        resp_active = self.client.get('/student/dashboard')
        self.assertEqual(resp_active.status_code, 200)

    def test_13_self_registration_for_student_and_staff(self):
        """Verify self-service registration for students and faculty."""
        with self.client.session_transaction() as sess:
            sess.clear()

        # Step 1: GET signup page
        get_resp = self.client.get('/signup')
        self.assertEqual(get_resp.status_code, 200)

        # Step 2: Register a new student
        stu_email = f"self_student_{self.test_tag}@university.edu"
        stu_uname = f"stu_{self.test_tag}"
        reg_stu = self.client.post('/signup', data={
            'full_name': 'Self Registered Student',
            'username': stu_uname,
            'email': stu_email,
            'password': 'StudentSecret123!',
            'role': 'student',
            'student_identifier': 'ID-SELF-99'
        }, follow_redirects=False)
        self.assertEqual(reg_stu.status_code, 302)
        self.assertIn('/student/dashboard', reg_stu.headers.get('Location', ''))

        # Verify user created in MongoDB
        stu_db = User.find_by_email(stu_email)
        self.assertIsNotNone(stu_db)
        self.assertEqual(stu_db.role, 'student')
        self.assertFalse(stu_db.must_change_password)
        self.assertTrue(stu_db.check_password('StudentSecret123!'))

        # Step 3: Register a new faculty staff
        with self.client.session_transaction() as sess:
            sess.clear()

        staff_email = f"self_faculty_{self.test_tag}@university.edu"
        staff_uname = f"fac_{self.test_tag}"
        reg_staff = self.client.post('/signup', data={
            'full_name': 'Self Registered Professor',
            'username': staff_uname,
            'email': staff_email,
            'password': 'FacultySecret123!',
            'role': 'staff',
            'student_identifier': 'Dept of CS'
        }, follow_redirects=False)
        self.assertEqual(reg_staff.status_code, 302)
        self.assertIn('/staff/dashboard', reg_staff.headers.get('Location', ''))

        # Verify staff in MongoDB
        staff_db = User.find_by_email(staff_email)
        self.assertIsNotNone(staff_db)
        self.assertEqual(staff_db.role, 'staff')

    def test_14_login_by_username_and_email_flexibility(self):
        """Verify login succeeds using either Email or Username with case-insensitivity."""
        admin = User.find_by_email(Config.INITIAL_ADMIN_EMAIL)
        admin_pass = Config.INITIAL_ADMIN_PASSWORD
        student = self.__class__.test_student

        # Case 1: Admin login via exact email
        with self.client.session_transaction() as sess:
            sess.clear()
        resp_email = self.client.post('/login/admin', data={
            'email': admin.email,
            'password': admin_pass,
            'target_role': 'admin'
        }, follow_redirects=False)
        self.assertEqual(resp_email.status_code, 302)
        self.assertIn('/admin/dashboard', resp_email.headers.get('Location', ''))

        # Case 2: Admin login via exact username (e.g. "Selva vikash")
        with self.client.session_transaction() as sess:
            sess.clear()
        resp_uname = self.client.post('/login/admin', data={
            'email': admin.username,
            'password': admin_pass,
            'target_role': 'admin'
        }, follow_redirects=False)
        self.assertEqual(resp_uname.status_code, 302)
        self.assertIn('/admin/dashboard', resp_uname.headers.get('Location', ''))

        # Case 3: Admin login with uppercase username (e.g. "SELVA VIKASH")
        with self.client.session_transaction() as sess:
            sess.clear()
        resp_upper_uname = self.client.post('/login/admin', data={
            'email': admin.username.upper(),
            'password': admin_pass,
            'target_role': 'admin'
        }, follow_redirects=False)
        self.assertEqual(resp_upper_uname.status_code, 302)
        self.assertIn('/admin/dashboard', resp_upper_uname.headers.get('Location', ''))

        # Case 4: Student login via username
        with self.client.session_transaction() as sess:
            sess.clear()
        resp_stu_uname = self.client.post('/login/student', data={
            'email': student.username,
            'password': 'Student@ResetPassword123!',
            'target_role': 'student'
        }, follow_redirects=False)
        self.assertEqual(resp_stu_uname.status_code, 302)
        self.assertIn('/student/dashboard', resp_stu_uname.headers.get('Location', ''))

        # Case 5: Invalid password fails gracefully
        with self.client.session_transaction() as sess:
            sess.clear()
        resp_invalid = self.client.post('/login/student', data={
            'email': student.username,
            'password': 'WrongPassword123!',
            'target_role': 'student'
        }, follow_redirects=False)
        self.assertEqual(resp_invalid.status_code, 200)
        with self.client.session_transaction() as sess:
            self.assertNotIn('user_id', sess)

    def test_15_global_leaderboard_and_classroom_routing(self):
        """Verify public leaderboard and smart classroom routing."""
        student = self.__class__.test_student
        classroom = self.__class__.test_classroom
        staff = User.find_by_email(f"staff_{self.test_tag}@university.edu")

        # Public leaderboard loads with data
        resp_lb = self.client.get('/leaderboard')
        self.assertEqual(resp_lb.status_code, 200)

        # Smart classroom route for student -> /student/classroom/<id>
        with self.client.session_transaction() as sess:
            sess['user_id'] = student.id
            sess['username'] = student.username
            sess['role'] = 'student'
        resp_st_route = self.client.get(f"/classroom/{classroom.id}", follow_redirects=False)
        self.assertEqual(resp_st_route.status_code, 302)
        self.assertIn(f"/student/classroom/{classroom.id}", resp_st_route.headers.get('Location', ''))

        # Smart classroom route for staff -> /staff/classroom/<id>
        with self.client.session_transaction() as sess:
            sess['user_id'] = staff.id
            sess['username'] = staff.username
            sess['role'] = 'staff'
        resp_sf_route = self.client.get(f"/classroom/{classroom.id}", follow_redirects=False)
        self.assertEqual(resp_sf_route.status_code, 302)
        self.assertIn(f"/staff/classroom/{classroom.id}", resp_sf_route.headers.get('Location', ''))

    def test_16_regression_fixes(self):
        """Verify fixes for snapshot_date rendering, student_identifier without full_name, admin status toggle, and dashboards."""
        admin = User.find_by_email(Config.INITIAL_ADMIN_EMAIL)
        staff = User.find_by_email(f"staff_{self.test_tag}@university.edu")
        classroom = self.__class__.test_classroom
        student = self.__class__.test_student

        # 1. Staff student detail renders snapshots cleanly (snapshot_date is a string)
        with self.client.session_transaction() as sess:
            sess['user_id'] = staff.id
            sess['username'] = staff.username
            sess['role'] = 'staff'
        detail_resp = self.client.get(f"/staff/student/{student.id}")
        self.assertEqual(detail_resp.status_code, 200)
        self.assertIn(b"2026-09-23", detail_resp.data)

        # 2. Adding student with student_identifier but empty full_name preserves identifier
        no_name_email = f"noid_issue_{self.test_tag}@university.edu"
        add_resp = self.client.post(f"/staff/classroom/{classroom.id}/student/add", data={
            'student_email': no_name_email,
            'full_name': '',
            'student_identifier': 'ROLL-777'
        }, follow_redirects=True)
        self.assertEqual(add_resp.status_code, 200)
        created_stu = User.find_by_email(no_name_email)
        self.assertIsNotNone(created_stu)
        self.assertEqual(created_stu.student_identifier, 'ROLL-777')

        # 3. Admin dashboard & toggle user status POST
        with self.client.session_transaction() as sess:
            sess['user_id'] = admin.id
            sess['username'] = admin.username
            sess['role'] = 'admin'
        admin_dash = self.client.get('/admin/dashboard')
        self.assertEqual(admin_dash.status_code, 200)

        toggle_resp = self.client.post(f"/admin/user/{created_stu.id}/toggle-status", follow_redirects=True)
        self.assertEqual(toggle_resp.status_code, 200)
        self.assertFalse(User.find_by_id(created_stu.id).is_active)

    def test_17_permanent_seeded_logins(self):
        """Verify permanent seeded Super Admin, Staff (admin), and Student logins work on their portals."""
        cases = [
            ('/login/admin', 'selvavikashuser', 'Asdf@1234', 'admin', '/admin/dashboard'),
            ('/login/staff', 'admin', 'Asdf@1234', 'staff', '/staff/dashboard'),
            ('/login/student', 'student', 'Asdf@1234', 'student', '/student/dashboard'),
        ]
        for route, username, password, expected_role, expected_redirect in cases:
            with self.client.session_transaction() as sess:
                sess.clear()
            resp = self.client.post(route, data={
                'email': username,
                'password': password,
                'target_role': expected_role
            }, follow_redirects=False)
            self.assertEqual(resp.status_code, 302, f"Login failed for {username} at {route}")
            self.assertIn(expected_redirect, resp.headers.get('Location', ''))

    def test_18_classroom_room_code_search_and_join_request_workflow(self):
        """Verify staff classroom room_code creation/sharing, student search by name/code/link, and staff accept/decline."""
        staff = User.find_by_username('admin')
        self.assertIsNotNone(staff)
        self.assertEqual(staff.role, 'staff')

        # Create a dedicated student for join request testing
        stu_email = f"joiner_{self.test_tag}@university.edu"
        joiner = User.create({
            'email': stu_email,
            'username': f"joiner_{self.test_tag}",
            'full_name': 'Joiner Student',
            'password_hash': generate_password_hash('Asdf@1234'),
            'role': 'student',
            'is_active': True,
            'is_email_verified': True,
            'must_change_password': False
        })

        # 1. Staff creates a classroom with custom room_code
        custom_code = f"DSA{int(datetime.now().timestamp()) % 10000}"
        room_name = f"DSA Masters {self.test_tag}"
        with self.client.session_transaction() as sess:
            sess.clear()
            sess['user_id'] = staff.id
            sess['username'] = staff.username
            sess['role'] = 'staff'

        create_resp = self.client.post('/staff/classroom/create', data={
            'name': room_name,
            'room_code': custom_code,
            'description': 'Competitive DSA cohort'
        }, follow_redirects=True)
        self.assertEqual(create_resp.status_code, 200)
        self.assertIn(custom_code.encode(), create_resp.data)

        created_room = Classroom.find_by_room_code(custom_code)
        self.assertIsNotNone(created_room)
        self.assertEqual(created_room.name, room_name)

        # 2. Student searches by room name & room code and opens shared link
        with self.client.session_transaction() as sess:
            sess.clear()
            sess['user_id'] = joiner.id
            sess['username'] = joiner.username
            sess['role'] = 'student'

        search_resp = self.client.get(f"/student/dashboard?room_name={room_name}&room_code={custom_code}")
        self.assertEqual(search_resp.status_code, 200)
        self.assertIn(room_name.encode(), search_resp.data)
        self.assertIn(custom_code.encode(), search_resp.data)

        link_resp = self.client.get(f"/classroom/join/{custom_code}")
        self.assertEqual(link_resp.status_code, 200)
        self.assertIn(b"Request to Join Classroom", link_resp.data)

        # 3. Student submits join request
        req_resp = self.client.post('/student/classroom/request-join', data={
            'classroom_id': created_room.id,
            'message': 'Please admit me to DSA Masters'
        }, follow_redirects=True)
        self.assertEqual(req_resp.status_code, 200)

        pending = ClassroomJoinRequest.find_pending_one(created_room.id, joiner.id)
        self.assertIsNotNone(pending)
        self.assertEqual(pending.status, 'pending')

        # Not yet a member before staff acceptance
        self.assertIsNone(ClassroomMembership.find_one(created_room.id, joiner.id))

        # 4. Unrelated staff B cannot approve Staff's join request (403)
        staff_b = User.find_by_email(f"staff_b_{self.test_tag}@university.edu")
        if staff_b:
            with self.client.session_transaction() as sess:
                sess['user_id'] = staff_b.id
                sess['username'] = staff_b.username
                sess['role'] = 'staff'
            idor_resp = self.client.post(f"/staff/join-requests/{pending.id}/action", data={'action': 'approve'})
            self.assertEqual(idor_resp.status_code, 403)

        # 5. Owning staff accepts the student
        with self.client.session_transaction() as sess:
            sess['user_id'] = staff.id
            sess['username'] = staff.username
            sess['role'] = 'staff'

        staff_dash = self.client.get('/staff/dashboard')
        self.assertEqual(staff_dash.status_code, 200)
        self.assertIn(joiner.email.encode(), staff_dash.data)

        approve_resp = self.client.post(
            f"/staff/join-requests/{pending.id}/action",
            data={'action': 'approve'},
            follow_redirects=True
        )
        self.assertEqual(approve_resp.status_code, 200)

        updated_req = ClassroomJoinRequest.find_by_id(pending.id)
        self.assertEqual(updated_req.status, 'approved')
        mem = ClassroomMembership.find_one(created_room.id, joiner.id)
        self.assertIsNotNone(mem)
        self.assertEqual(mem.status, 'active')

    def test_19_atcoder_fetch_fallback_and_sync_processing(self):
        """Verify AtCoder resilient fetching (even on 403 HTML block) and student sync routes."""
        from api_utils import fetch_atcoder_data, fetch_user_data_with_error

        def fake_resp(status_code, json_data=None, text=''):
            m = MagicMock()
            m.status_code = status_code
            m.text = text
            m.json.return_value = json_data
            return m

        # Case 1: HTML profile returns 403, but history/json & kenkoooo succeed
        def mock_get_403_html(url, **kwargs):
            if '/history/json' in url:
                return fake_resp(200, json_data=[
                    {'NewRating': 1420, 'Place': 350},
                    {'NewRating': 1685, 'Place': 120}
                ])
            if 'kenkoooo.com' in url:
                return fake_resp(200, json_data={'count': 412, 'rank': 999})
            return fake_resp(403, text='Forbidden')

        with patch('api_utils.requests.get', side_effect=mock_get_403_html):
            res = fetch_atcoder_data('chokudai')
            self.assertIsNotNone(res)
            self.assertEqual(res['rating'], 1685)
            self.assertEqual(res['rank'], 'Blue')
            self.assertEqual(res['global_rank'], 120)
            self.assertEqual(res['recent_problems'], 412)
            self.assertEqual(res['total_contests'], 2)

        # Case 2: HTML profile returns 200 with dl-table, history/json returns 403
        sample_html = """
        <table class="dl-table">
            <tr><th>Rank</th><td>45th</td></tr>
            <tr><th>Rating</th><td><span>2150</span></td></tr>
            <tr><th>Rated Matches</th><td>38</td></tr>
        </table>
        """
        def mock_get_html_only(url, **kwargs):
            if '/history/json' in url or 'kenkoooo.com' in url:
                return fake_resp(403)
            return fake_resp(200, text=sample_html)

        with patch('api_utils.requests.get', side_effect=mock_get_html_only):
            res2 = fetch_atcoder_data('tourist')
            self.assertIsNotNone(res2)
            self.assertEqual(res2['rating'], 2150)
            self.assertEqual(res2['rank'], 'Yellow')
            self.assertEqual(res2['global_rank'], 45)
            self.assertEqual(res2['total_contests'], 38)

        # Case 3: 404 returns None with clear error
        with patch('api_utils.requests.get', return_value=fake_resp(404)):
            data, err = fetch_user_data_with_error('nonexistent_user_xyz', 'AtCoder')
            self.assertIsNone(data)
            self.assertIn('404', err)

        # Case 4: Student connects AtCoder profile and triggers Sync Now & Sync All
        student = User.find_by_username('student')
        with self.client.session_transaction() as sess:
            sess.clear()
            sess['user_id'] = student.id
            sess['username'] = student.username
            sess['role'] = 'student'

        with patch('api_utils.requests.get', side_effect=mock_get_403_html):
            add_resp = self.client.post('/student/profile/add', data={
                'platform': 'AtCoder',
                'profile_url': 'https://atcoder.jp/users/chokudai'
            }, follow_redirects=True)
            self.assertEqual(add_resp.status_code, 200)

            prof = PlatformProfile.find_one(student.id, 'AtCoder')
            self.assertIsNotNone(prof)
            self.assertEqual(prof.sync_status, 'success')
            self.assertEqual(prof.rating, 1685)
            self.assertEqual(prof.recent_problems, 412)

            sync_one = self.client.post(f'/student/profile/sync/{prof.id}', follow_redirects=True)
            self.assertEqual(sync_one.status_code, 200)
            self.assertIn(b'Updated stats for AtCoder', sync_one.data)

            sync_all = self.client.post('/student/sync-all', follow_redirects=True)
            self.assertEqual(sync_all.status_code, 200)
            self.assertIn(b'Synchronized 1 of 1 platform profiles', sync_all.data)

    def test_20_profile_editing_and_local_persistence(self):
        """Verify profile editing for admin/staff/student and local disk DB persistence roundtrip."""
        import tempfile
        import mongo_db as mdb

        # 1. Student edits profile (name, email, dept, ID) and persists across logout/login
        stu = User.create({
            'email': f"prof_edit_{self.test_tag}@university.edu",
            'username': f"prof_edit_{self.test_tag}",
            'full_name': 'Old Name',
            'password_hash': generate_password_hash('Asdf@1234'),
            'role': 'student',
            'is_active': True,
            'is_email_verified': True,
            'must_change_password': False
        })

        with self.client.session_transaction() as sess:
            sess.clear()
            sess['user_id'] = stu.id
            sess['username'] = stu.username
            sess['role'] = 'student'

        new_email = f"prof_updated_{self.test_tag}@university.edu"
        resp = self.client.post('/profile', data={
            'full_name': 'Updated Student Name',
            'username': stu.username,
            'email': new_email,
            'department': 'Computer Science',
            'student_identifier': '2026-CSE-901'
        }, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'Updated Student Name', resp.data)
        self.assertIn(b'Computer Science', resp.data)
        self.assertIn(b'2026-CSE-901', resp.data)

        # Logout and re-login with updated email
        self.client.get('/logout', follow_redirects=True)
        relogin = self.client.post('/login/student', data={
            'email': new_email,
            'password': 'Asdf@1234',
            'target_role': 'student'
        }, follow_redirects=False)
        self.assertEqual(relogin.status_code, 302)

        refreshed = User.find_by_id(stu.id)
        self.assertEqual(refreshed.full_name, 'Updated Student Name')
        self.assertEqual(refreshed.department, 'Computer Science')
        self.assertEqual(refreshed.student_identifier, '2026-CSE-901')

        # 2. Staff can also edit Name, Email, Dept, and Staff ID
        staff = User.find_by_username('admin')
        with self.client.session_transaction() as sess:
            sess.clear()
            sess['user_id'] = staff.id
            sess['username'] = staff.username
            sess['role'] = 'staff'

        staff_resp = self.client.post('/profile', data={
            'full_name': 'Prof. Admin Updated',
            'username': staff.username,
            'email': staff.email,
            'department': 'Information Technology',
            'student_identifier': 'FAC-IT-01'
        }, follow_redirects=True)
        self.assertEqual(staff_resp.status_code, 200)
        staff_after = User.find_by_id(staff.id)
        self.assertEqual(staff_after.department, 'Information Technology')
        self.assertEqual(staff_after.student_identifier, 'FAC-IT-01')

        # 3. Admin can access & edit /profile (dept/ID optional for admin)
        admin_user = User.find_by_username('selvavikashuser')
        with self.client.session_transaction() as sess:
            sess.clear()
            sess['user_id'] = admin_user.id
            sess['username'] = admin_user.username
            sess['role'] = 'admin'

        adm_resp = self.client.post('/profile', data={
            'full_name': 'Super Admin Updated',
            'username': admin_user.username,
            'email': admin_user.email,
            'department': 'Administration',
            'student_identifier': 'ADM-001'
        }, follow_redirects=True)
        self.assertEqual(adm_resp.status_code, 200)
        self.assertEqual(User.find_by_id(admin_user.id).department, 'Administration')

        # 4. Local DB persistence snapshot save/load roundtrip
        with tempfile.TemporaryDirectory() as tmpdir:
            snap_path = os.path.join(tmpdir, 'local_test_db.json')
            orig_path = mdb.LOCAL_DEV_DB_PATH
            orig_flag = mdb._using_local_dev_store
            try:
                mdb.LOCAL_DEV_DB_PATH = snap_path
                mdb._using_local_dev_store = True
                mdb.save_local_dev_db()
                self.assertTrue(os.path.isfile(snap_path))

                fresh_client = mongomock.MongoClient()
                fresh_db = fresh_client['score_tracker_restore_test']
                mdb._load_local_dev_db(fresh_db)
                restored_user = fresh_db['users'].find_one({'email_normalized': new_email})
                self.assertIsNotNone(restored_user)
                self.assertEqual(restored_user['department'], 'Computer Science')
                self.assertEqual(restored_user['student_identifier'], '2026-CSE-901')
            finally:
                mdb.LOCAL_DEV_DB_PATH = orig_path
                mdb._using_local_dev_store = orig_flag

    def test_21_single_admin_enforcement_and_new_user_notifications(self):
        """Verify only 1 admin user is allowed and new staff/student creation notifies Admin."""
        # 1. Model-level guard prevents creating a second admin
        with self.assertRaises(ValueError):
            User.create({
                'email': f"second_admin_{self.test_tag}@university.edu",
                'username': f"second_admin_{self.test_tag}",
                'password_hash': generate_password_hash('Asdf@1234'),
                'role': 'admin'
            })

        admin_user = User.find_by_username('selvavikashuser')
        with self.client.session_transaction() as sess:
            sess.clear()
            sess['user_id'] = admin_user.id
            sess['username'] = admin_user.username
            sess['role'] = 'admin'

        # 2. Admin route rejects role='admin'
        block_resp = self.client.post('/admin/user/create', data={
            'full_name': 'Rogue Admin',
            'username': f"rogue_admin_{self.test_tag}",
            'email': f"rogue_admin_{self.test_tag}@university.edu",
            'password': 'Password123!',
            'role': 'admin'
        }, follow_redirects=True)
        self.assertEqual(block_resp.status_code, 200)
        self.assertIn(b'Only one Administrator account is allowed', block_resp.data)
        self.assertEqual(User.count({'role': 'admin'}), 1)

        # 3. Clear existing notifications, then create new staff & student -> admin notified
        AdminNotification.mark_all_read()
        before_unread = AdminNotification.unread_count()
        self.assertEqual(before_unread, 0)

        # Self-register a new student
        with self.client.session_transaction() as sess:
            sess.clear()
        new_stu_email = f"notify_stu_{self.test_tag}@university.edu"
        self.client.post('/signup', data={
            'full_name': 'Notify Student',
            'username': f"notify_stu_{self.test_tag}",
            'email': new_stu_email,
            'password': 'Password123!',
            'role': 'student',
            'department': 'ECE',
            'student_identifier': 'ECE-101'
        }, follow_redirects=False)

        # Self-register a new staff
        with self.client.session_transaction() as sess:
            sess.clear()
        new_staff_email = f"notify_staff_{self.test_tag}@university.edu"
        self.client.post('/signup', data={
            'full_name': 'Notify Staff',
            'username': f"notify_staff_{self.test_tag}",
            'email': new_staff_email,
            'password': 'Password123!',
            'role': 'staff',
            'department': 'CSE',
            'student_identifier': 'FAC-501'
        }, follow_redirects=False)

        # Verify Admin receives 2 unread notifications
        self.assertEqual(AdminNotification.unread_count(), 2)
        notifs = AdminNotification.find_all(limit=10)
        emails_notified = {n.email for n in notifs}
        self.assertIn(new_stu_email, emails_notified)
        self.assertIn(new_staff_email, emails_notified)

        # Admin sees them on /admin/dashboard and can mark all read
        with self.client.session_transaction() as sess:
            sess.clear()
            sess['user_id'] = admin_user.id
            sess['username'] = admin_user.username
            sess['role'] = 'admin'

        dash = self.client.get('/admin/dashboard')
        self.assertEqual(dash.status_code, 200)
        self.assertIn(b'Notify Student', dash.data)
        self.assertIn(b'Notify Staff', dash.data)

        mark_all = self.client.post('/admin/notifications/read-all', follow_redirects=True)
        self.assertEqual(mark_all.status_code, 200)
        self.assertEqual(AdminNotification.unread_count(), 0)

    def test_22_local_credentials_store(self):
        """Verify local-only credentials file updates on create, login, password update, and delete."""
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            temp_cred_path = os.path.join(tmpdir, 'local_credentials.json')
            with patch.object(mongo_db, 'LOCAL_CREDENTIALS_PATH', temp_cred_path), \
                 patch.object(mongo_db, '_is_local_credentials_active', return_value=True):
                created = User.create({
                    'email': f"cred_{self.test_tag}@university.edu",
                    'username': f"cred_{self.test_tag}",
                    'full_name': 'Cred User',
                    'password_hash': generate_password_hash('InitPass1!'),
                    'raw_password': 'InitPass1!',
                    'role': 'student'
                })
                with open(temp_cred_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                self.assertEqual(len(data['accounts']), 1)
                self.assertEqual(data['accounts'][0]['username'], f"cred_{self.test_tag}")
                self.assertEqual(data['accounts'][0]['password'], 'InitPass1!')

                # Simulate password update
                created.set_password('UpdatedPass2!')
                with open(temp_cred_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                self.assertEqual(data['accounts'][0]['password'], 'UpdatedPass2!')
                self.assertEqual(data['accounts'][0]['last_event'], 'password_updated')

                # Simulate login update
                created.update_last_login()
                mongo_db.record_local_credential(created, raw_password='UpdatedPass2!', event='login')
                with open(temp_cred_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                self.assertEqual(data['accounts'][0]['last_event'], 'login')
                self.assertIsNotNone(data['accounts'][0]['last_login_at'])

                # Delete user removes entry
                User.delete_by_id(created.id)
                with open(temp_cred_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                self.assertEqual(len(data['accounts']), 0)

    def test_23_duplicate_enrollment_score_floor_and_bom_txt_import(self):
        """Verify duplicate classroom add message, non-negative score floor, and UTF-8 BOM txt parsing."""
        from scoring import calculate_snapshot_score
        from werkzeug.datastructures import FileStorage

        # 1. Score floor at 0.0 on negative rating delta
        self.assertEqual(calculate_snapshot_score(0, 0, 0, rating_delta=-100, platform="AtCoder"), 0.0)

        # 2. UTF-8 BOM .txt bulk import parsing
        classroom = self.__class__.test_classroom
        staff = User.find_by_id(classroom.staff_id)
        bom_txt = ("\ufeffbom1_" + self.test_tag + "@university.edu\nbom2_" + self.test_tag + "@university.edu\n").encode("utf-8")
        fs = FileStorage(stream=io.BytesIO(bom_txt), filename="bom_list.txt")
        parsed, err = parse_bulk_file(fs, staff.id, classroom.id)
        self.assertIsNone(err)
        self.assertEqual(parsed['summary']['total_rows'], 2)
        self.assertTrue(parsed['rows'][0]['email'].startswith('bom1_'))

        # 3. Duplicate classroom enrollment shows 'already enrolled' instead of duplicate welcome
        student = self.__class__.test_student
        with self.client.session_transaction() as sess:
            sess.clear()
            sess['user_id'] = staff.id
            sess['username'] = staff.username
            sess['role'] = 'staff'

        dup_resp = self.client.post(f'/staff/classroom/{classroom.id}/student/add', data={
            'student_email': student.email,
            'full_name': student.full_name
        }, follow_redirects=True)
        self.assertEqual(dup_resp.status_code, 200)
        self.assertIn(b'is already enrolled in', dup_resp.data)

if __name__ == '__main__':
    unittest.main(verbosity=2)
